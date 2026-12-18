/* 影像馆：主页壁纸（天文机构 / 影像册 / 自定义 / 收藏）
 * 依赖后端 wallpapers.py：图片全在 E:\行星音乐\影像图片，断网可用。
 */
(function () {
  'use strict';

  var LS = {
    mode: 'wallMode',
    cur: 'wallCurrent',
    dark: 'wallDark',
    glass: 'wallGlass',
    fav: 'wallFavs',
    pool: 'wallPool',
    tab: 'wallTab'
  };

  function read(key, fallback) {
    try {
      var raw = localStorage.getItem(key);
      if (raw === null) return fallback;
      return JSON.parse(raw);
    } catch (e) { return fallback; }
  }
  function write(key, value) {
    try { localStorage.setItem(key, JSON.stringify(value)); } catch (e) {}
  }

  var state = {
    mode: read(LS.mode, 'photo'),          // photo | dark | glass
    dark: read(LS.dark, 0.55),
    glass: read(LS.glass, 0.55),
    pool: read(LS.pool, 'collection'),     // collection | all | fav
    favs: read(LS.fav, []),
    tab: read(LS.tab, 'org'),
    current: read(LS.cur, null),
    albums: [],
    cache: Object.create(null),
    busy: false
  };
  if (!Array.isArray(state.favs)) state.favs = [];
  if (state.mode !== 'dark' && state.mode !== 'glass') state.mode = 'photo';

  /* ---------------------------------------------------------- 底图图层 */

  var bgEl = document.getElementById('appBg');
  var bg2 = document.createElement('div');
  bg2.className = 'app-bg wall-bg-2';
  bg2.setAttribute('aria-hidden', 'true');
  if (bgEl && bgEl.parentNode) bgEl.parentNode.insertBefore(bg2, bgEl.nextSibling);

  var veil = document.createElement('div');
  veil.className = 'wall-veil';
  veil.setAttribute('aria-hidden', 'true');
  document.body.appendChild(veil);

  var edge = document.createElement('div');
  edge.className = 'wall-edge';
  edge.setAttribute('aria-hidden', 'true');
  document.body.appendChild(edge);

  function applyVisual() {
    document.body.classList.toggle('wall-dark', state.mode === 'dark');
    document.body.classList.toggle('wall-glass', state.mode === 'glass');
    document.body.style.setProperty('--wall-dark', String(state.dark));
    document.body.style.setProperty('--wall-glass', String(state.glass));
  }

  function showPhoto(url, instant) {
    if (!bgEl || !url) return;
    if (instant) {
      bgEl.style.backgroundImage = 'url("' + url + '")';
      bgEl.classList.add('on');
      return;
    }
    var probe = new Image();
    probe.onload = function () {
      bg2.style.backgroundImage = 'url("' + url + '")';
      bg2.classList.add('on');
      setTimeout(function () {
        bgEl.style.backgroundImage = 'url("' + url + '")';
        bgEl.classList.add('on');
        bg2.classList.remove('on');
      }, 760);
    };
    probe.onerror = function () {
      bgEl.style.backgroundImage = 'url("' + url + '")';
      bgEl.classList.add('on');
    };
    probe.src = url;
  }

  function useItem(item, silent) {
    if (!item) return;
    state.current = item;
    write(LS.cur, item);
    showPhoto(item.src);
    if (window.setHomePhotoBackdrop) {
      try { window.setHomePhotoBackdrop(item.src); } catch (e) {}
    }
    if (!silent) flash(item.title || '主页影像已更换');
  }

  /* ---------------------------------------------------------- 小提示 */

  var toast = null;
  var toastTimer = 0;
  function flash(text) {
    if (!text) return;
    if (!toast) {
      toast = document.createElement('div');
      toast.className = 'wall-toast';
      document.body.appendChild(toast);
    }
    toast.textContent = text;
    toast.classList.add('on');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { toast.classList.remove('on'); }, 1900);
  }

  /* ---------------------------------------------------------- 轮换 */

  function rotate(dir) {
    if (state.busy) return;
    state.busy = true;
    var url = '/api/wall/' + (dir === 'prev' ? 'prev' : 'next');
    var q = [];
    if (dir !== 'prev') {
      q.push('pool=' + encodeURIComponent(state.pool));
      if (state.pool === 'fav') q.push('faves=' + encodeURIComponent(JSON.stringify(state.favs)));
    }
    if (q.length) url += '?' + q.join('&');
    fetch(url, { cache: 'no-store' })
      .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
      .then(function (res) {
        if (!res.ok || !res.d || !res.d.item) {
          flash((res.d && res.d.error) || '暂无可用影像');
          return;
        }
        useItem(res.d.item);
      })
      .catch(function () { flash('切换影像失败'); })
      .then(function () { state.busy = false; });
  }

  /* ---------------------------------------------------------- 右键菜单 */

  var menu = null;
  function closeMenu() {
    if (menu) { menu.remove(); menu = null; }
  }
  function ensureMenu() {
    if (menu) return menu;
    menu = document.createElement('div');
    menu.className = 'wall-menu';
    menu.setAttribute('role', 'menu');
    var ITEMS = [
      { id: 'prev', label: '上一张影像' },
      { id: 'next', label: '下一张影像' },
      { id: 'open', label: '打开影像馆' },
      { id: 'custom', label: '自定义影像' }
    ];
    ITEMS.forEach(function (it) {
      var b = document.createElement('button');
      b.type = 'button';
      b.textContent = it.label;
      b.dataset.act = it.id;
      b.addEventListener('click', function (e) {
        e.stopPropagation();
        closeMenu();
        if (it.id === 'prev') rotate('prev');
        else if (it.id === 'next') rotate('next');
        else if (it.id === 'open') openGallery('org');
        else if (it.id === 'custom') openGallery('custom');
      });
      menu.appendChild(b);
    });
    document.body.appendChild(menu);
    return menu;
  }

  function onContextMenu(e) {
    var immersive = document.getElementById('immersive');
    if (immersive && !immersive.hidden) return;
    var settings = document.getElementById('settings');
    if (settings && !settings.hidden) return;
    var t = e.target;
    if (!t || t.closest('.results-wrap .main-col .results') || t.closest('.queue-col')) return;
    if (t.closest('.player') || t.closest('.topbar') || t.closest('.windowbar')) return;
    if (t.closest('input, textarea')) return;
    var home = document.getElementById('placeholder');
    var inHome = (home && home.contains(t)) || t === document.body || t === document.documentElement ||
                 (bgEl && t === bgEl);
    if (!inHome) return;
    e.preventDefault();
    var m = ensureMenu();
    m.classList.add('on');
    var w = m.offsetWidth, h = m.offsetHeight;
    var x = Math.min(e.clientX, window.innerWidth - w - 10);
    var y = Math.min(e.clientY, window.innerHeight - h - 10);
    m.style.left = Math.max(8, x) + 'px';
    m.style.top = Math.max(8, y) + 'px';
  }
  document.addEventListener('contextmenu', onContextMenu);
  document.addEventListener('click', closeMenu);
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape') closeMenu(); });
  window.addEventListener('blur', closeMenu);

  /* ---------------------------------------------------------- 影像馆面板 */

  var group = document.getElementById('wallGroup');
  var tabsEl = document.getElementById('wallTabs');
  var bodyEl = document.getElementById('wallBody');
  var statusEl = document.getElementById('wallStatus');

  var TABS = [
    { id: 'org', label: '天文机构' },
    { id: 'collection', label: '影像册' },
    { id: 'custom', label: '自定义影像' },
    { id: 'fav', label: '收藏图集' }
  ];

  function setStatus(text) {
    if (statusEl) statusEl.textContent = text || '';
  }

  function openGallery(tab) {
    if (window.openSettings) window.openSettings('wallGroup');
    else {
      var s = document.getElementById('settings');
      if (s) s.hidden = false;
    }
    if (tab) {
      state.tab = tab;
      write(LS.tab, tab);
    }
    buildTabs();
    renderBody();
    var card = document.querySelector('.settings-card');
    if (card) card.classList.add('wall-wide');
    setTimeout(function () {
      if (group) group.scrollIntoView({ block: 'start', behavior: 'smooth' });
    }, 60);
  }
  window.openWallGallery = openGallery;

  function buildTabs() {
    if (!tabsEl) return;
    tabsEl.innerHTML = '';
    TABS.forEach(function (t) {
      var b = document.createElement('button');
      b.type = 'button';
      b.className = 'chip' + (state.tab === t.id ? ' on' : '');
      b.innerHTML = '<span class="dot"></span>' + t.label;
      b.addEventListener('click', function (e) {
        e.stopPropagation();
        state.tab = t.id;
        write(LS.tab, t.id);
        buildTabs();
        renderBody();
      });
      tabsEl.appendChild(b);
    });
  }

  function albumById(id) {
    for (var i = 0; i < state.albums.length; i++) {
      if (state.albums[i].id === id) return state.albums[i];
    }
    return null;
  }

  function isFav(albumId, file) {
    return state.favs.some(function (f) { return f.album === albumId && f.file === file; });
  }

  function toggleFav(item) {
    var idx = -1;
    for (var i = 0; i < state.favs.length; i++) {
      if (state.favs[i].album === item.album && state.favs[i].file === item.file) { idx = i; break; }
    }
    if (idx >= 0) state.favs.splice(idx, 1);
    else state.favs.push({ album: item.album, file: item.file, title: item.title, thumb: item.thumb, src: item.src });
    write(LS.fav, state.favs);
    if (state.tab === 'fav') renderBody();
    else if (item._star) item._star.classList.toggle('on', isFav(item.album, item.file));
  }

  function tile(item, opts) {
    opts = opts || {};
    var wrap = document.createElement('button');
    wrap.type = 'button';
    wrap.className = 'wall-tile';
    wrap.title = (item.title || '') + (item.w && item.h ? ' · ' + item.w + '×' + item.h : '');
    var img = document.createElement('img');
    img.loading = 'lazy';
    img.alt = item.title || '天文影像';
    img.src = item.thumb || item.src;
    wrap.appendChild(img);
    if (state.current && state.current.album === item.album && state.current.file === item.file) {
      wrap.classList.add('on');
    }
    wrap.addEventListener('click', function () {
      fetch('/api/wall/pick', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ album: item.album, file: item.file })
      }).catch(function () {});
      useItem(item);
      saveMode('photo');
      Array.prototype.forEach.call(document.querySelectorAll('.wall-tile'), function (t) { t.classList.remove('on'); });
      wrap.classList.add('on');
    });

    var star = document.createElement('span');
    star.className = 'wall-star' + (isFav(item.album, item.file) ? ' on' : '');
    star.innerHTML = '★';
    star.title = '收藏到图集';
    star.addEventListener('click', function (e) {
      e.stopPropagation();
      item._star = star;
      toggleFav(item);
      star.classList.toggle('on', isFav(item.album, item.file));
    });
    wrap.appendChild(star);

    if (opts.removable) {
      var del = document.createElement('span');
      del.className = 'wall-del';
      del.innerHTML = '✕';
      del.title = '从收藏移除';
      del.addEventListener('click', function (e) {
        e.stopPropagation();
        toggleFav(item);
      });
      wrap.appendChild(del);
    }
    if (opts.caption !== false) {
      var cap = document.createElement('span');
      cap.className = 'wall-tile-name';
      cap.textContent = item.title || '';
      wrap.appendChild(cap);
    }
    if (typeof opts.tagOf === 'function') {
      var tagText = opts.tagOf(item);
      if (tagText) {
        var tag = document.createElement('span');
        tag.className = 'wall-tile-tag';
        tag.textContent = tagText;
        wrap.appendChild(tag);
      }
    }
    return wrap;
  }

  function grid(items, opts) {
    var g = document.createElement('div');
    g.className = 'wall-grid';
    items.forEach(function (it) { g.appendChild(tile(it, opts)); });
    return g;
  }

  function folderRow(album, onOpen) {
    var row = document.createElement('button');
    row.type = 'button';
    row.className = 'wall-folder';
    var name = document.createElement('span');
    name.className = 'wall-folder-name';
    name.textContent = album.name;
    var meta = document.createElement('span');
    meta.className = 'wall-folder-count';
    meta.textContent = album.count ? album.count + ' 张' : '待下载';
    row.appendChild(name);
    row.appendChild(meta);
    row.addEventListener('click', function (e) {
      e.stopPropagation();
      onOpen(row);
    });
    return row;
  }

  function loadAlbum(albumId) {
    if (state.cache[albumId]) return Promise.resolve(state.cache[albumId]);
    return fetch('/api/wall/album/' + encodeURIComponent(albumId), { cache: 'no-store' })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        state.cache[albumId] = d;
        return d;
      });
  }

  function albumShelf(list) {
    var box = document.createElement('div');
    box.className = 'wall-shelf';
    list.forEach(function (album) {
      var row = folderRow(album, function (rowEl) {
        var next = rowEl.nextSibling;
        if (next && next.classList && next.classList.contains('wall-shelf-body')) {
          next.remove();
          rowEl.classList.remove('open');
          return;
        }
        Array.prototype.forEach.call(box.querySelectorAll('.wall-shelf-body'), function (n) { n.remove(); });
        Array.prototype.forEach.call(box.querySelectorAll('.wall-folder'), function (n) { n.classList.remove('open'); });
        var panel = document.createElement('div');
        panel.className = 'wall-shelf-body';
        panel.textContent = '正在读取…';
        rowEl.parentNode.insertBefore(panel, rowEl.nextSibling);
        rowEl.classList.add('open');
        loadAlbum(album.id).then(function (d) {
          panel.innerHTML = '';
          var items = (d && d.items) || [];
          if (!items.length) {
            panel.textContent = '这个相册还没有下载到图片。';
            return;
          }
          var head = document.createElement('div');
          head.className = 'wall-shelf-note';
          head.textContent = album.name + ' · ' + items.length + ' 张（本地离线，点击设为壁纸，★ 收藏）';
          panel.appendChild(head);
          panel.appendChild(grid(items));
        }).catch(function () { panel.textContent = '读取失败，请稍后重试。'; });
      });
      box.appendChild(row);
    });
    return box;
  }

  function saveMode(mode) {
    state.mode = mode;
    write(LS.mode, mode);
    applyVisual();
    if (state.tab === 'custom') renderBody();
  }

  function renderCustom(container) {
    var note = document.createElement('div');
    note.className = 'wall-note';
    note.textContent = '从电脑里选一张图做主页影像（建议 1080P 以上，会自动转存到「自定义影像」，断网也能用）。';
    container.appendChild(note);

    var pick = document.createElement('button');
    pick.type = 'button';
    pick.className = 'wall-action';
    pick.textContent = '选择本地图片…';
    var fileInput = document.createElement('input');
    fileInput.type = 'file';
    fileInput.accept = 'image/*';
    fileInput.style.display = 'none';
    pick.addEventListener('click', function () { fileInput.click(); });
    fileInput.addEventListener('change', function () {
      var f = fileInput.files && fileInput.files[0];
      if (!f) return;
      setStatus('正在导入…');
      var reader = new FileReader();
      reader.onload = function () {
        fetch('/api/wall/import', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ name: f.name, data: String(reader.result || '') })
        })
          .then(function (r) { return r.json(); })
          .then(function (d) {
            if (!d || !d.ok) { setStatus((d && d.error) || '导入失败'); return; }
            state.cache = Object.create(null);
            useItem(d.item);
            saveMode('photo');
            setStatus('已导入并设为壁纸：' + (d.item.title || ''));
            renderBody();
          })
          .catch(function () { setStatus('导入失败，请重试'); });
      };
      reader.readAsDataURL(f);
      fileInput.value = '';
    });
    container.appendChild(pick);
    container.appendChild(fileInput);

    var styleTitle = document.createElement('div');
    styleTitle.className = 'settings-sub';
    styleTitle.textContent = '背景风格';
    container.appendChild(styleTitle);

    var chips = document.createElement('div');
    chips.className = 'chips';
    [
      { id: 'photo', label: '照片' },
      { id: 'dark', label: '透明黑' },
      { id: 'glass', label: '液态玻璃' }
    ].forEach(function (m) {
      var c = document.createElement('button');
      c.type = 'button';
      c.className = 'chip' + (state.mode === m.id ? ' on' : '');
      c.innerHTML = '<span class="dot"></span>' + m.label;
      c.addEventListener('click', function (e) {
        e.stopPropagation();
        saveMode(m.id);
      });
      chips.appendChild(c);
    });
    container.appendChild(chips);

    function slider(label, value, onInput) {
      var row = document.createElement('label');
      row.className = 'wall-slider';
      var span = document.createElement('span');
      span.textContent = label;
      var input = document.createElement('input');
      input.type = 'range';
      input.min = '0';
      input.max = '100';
      input.value = String(Math.round(value * 100));
      var out = document.createElement('b');
      out.textContent = input.value + '%';
      input.addEventListener('input', function () {
        out.textContent = input.value + '%';
        onInput(Number(input.value) / 100);
      });
      row.appendChild(span);
      row.appendChild(input);
      row.appendChild(out);
      return row;
    }

    if (state.mode === 'dark') {
      container.appendChild(slider('黑度', state.dark, function (v) {
        state.dark = v; write(LS.dark, v); applyVisual();
      }));
      var tip = document.createElement('div');
      tip.className = 'wall-note';
      tip.textContent = '越黑越压得住文字，越淡越能看清背后的照片。';
      container.appendChild(tip);
    } else if (state.mode === 'glass') {
      container.appendChild(slider('透明白', state.glass, function (v) {
        state.glass = v; write(LS.glass, v); applyVisual();
      }));
      var tip2 = document.createElement('div');
      tip2.className = 'wall-note';
      tip2.textContent = '整张壁纸会被打柔，四周留一圈约 0.5cm 的渐变毛玻璃，过渡是连续的，不会分层。';
      container.appendChild(tip2);
    }

    var sub = document.createElement('div');
    sub.className = 'settings-sub';
    sub.textContent = '已导入的自定义影像';
    container.appendChild(sub);

    loadAlbum('custom').then(function (d) {
      var items = (d && d.items) || [];
      if (!items.length) {
        var empty = document.createElement('div');
        empty.className = 'wall-note';
        empty.textContent = '还没有导入过图片。';
        container.appendChild(empty);
        return;
      }
      container.appendChild(grid(items));
    }).catch(function () {});
  }

  /* 影像册：不分国家，所有图（机构 + 各国影像）平铺成一面墙，先露 7 张 */
  var FLAT_FIRST = 7;

  function renderFlat(kind) {
    var list = state.albums.filter(function (a) { return a.kind === kind || a.kind === 'org'; });
    if (!list.length) { setStatus('正在读取影像库…'); return; }

    var note = document.createElement('div');
    note.className = 'wall-note';
    note.textContent = '所有天文台与各国夜空影像都在这里，点一张就设为主页底图，★ 收进图集。';
    bodyEl.appendChild(note);

    var holder = document.createElement('div');
    holder.textContent = '正在读取…';
    bodyEl.appendChild(holder);

    var shortOf = Object.create(null);
    list.forEach(function (a) {
      var s = (a.country || a.name || '').replace(/^影像册\s*·\s*/, '');
      shortOf[a.id] = s;
    });

    Promise.all(list.map(function (a) { return loadAlbum(a.id).catch(function () { return null; }); }))
      .then(function (ds) {
        var seen = Object.create(null);
        var items = [];
        ds.forEach(function (d) {
          ((d && d.items) || []).forEach(function (it) {
            var key = it.album + '/' + it.file;
            if (seen[key]) return;
            seen[key] = 1;
            items.push(it);
          });
        });
        holder.innerHTML = '';
        if (!items.length) { holder.textContent = '影像册还没有图片。'; return; }
        var head = document.createElement('div');
        head.className = 'wall-shelf-note';
        head.textContent = '全部影像 · 共 ' + items.length + ' 张（本地离线，点图即换，★ 收藏）';
        holder.appendChild(head);

        var tagOf = function (it) { return shortOf[it.album] || ''; };
        holder.appendChild(grid(items.slice(0, FLAT_FIRST), { tagOf: tagOf }));

        if (items.length > FLAT_FIRST) {
          var rest = document.createElement('div');
          rest.className = 'wall-fold';
          holder.appendChild(rest);

          var more = document.createElement('button');
          more.type = 'button';
          more.className = 'wall-action wall-more';
          more.textContent = '展开全部 · 还有 ' + (items.length - FLAT_FIRST) + ' 张';
          more.addEventListener('click', function (e) {
            e.stopPropagation();
            more.remove();
            rest.appendChild(grid(items.slice(FLAT_FIRST), { tagOf: tagOf }));

            var fold = document.createElement('button');
            fold.type = 'button';
            fold.className = 'wall-action wall-fold-btn';
            fold.textContent = '收起';
            fold.addEventListener('click', function (ev) {
              ev.stopPropagation();
              rest.innerHTML = '';
              holder.insertBefore(more, rest);
              fold.remove();
            });
            rest.appendChild(fold);
          });
          holder.appendChild(more);
        }
      })
      .catch(function () { holder.textContent = '读取失败，请稍后重试。'; });
  }

  function renderBody() {
    if (!bodyEl) return;
    bodyEl.innerHTML = '';
    setStatus('');

    if (state.tab === 'custom') {
      renderCustom(bodyEl);
      return;
    }

    if (state.tab === 'fav') {
      if (!state.favs.length) {
        var empty = document.createElement('div');
        empty.className = 'wall-note';
        empty.textContent = '还没有收藏。在「天文机构」「影像册」里点图片右下角的 ★ 收藏，这里就会留一份，轮换时优先用它们。';
        bodyEl.appendChild(empty);
        return;
      }
      var head = document.createElement('div');
      head.className = 'wall-shelf-note';
      head.textContent = '收藏图集 · ' + state.favs.length + ' 张（已在本地，断网可用）';
      bodyEl.appendChild(head);
      bodyEl.appendChild(grid(state.favs.map(function (f) {
        return { album: f.album, file: f.file, title: f.title, thumb: f.thumb, src: f.src };
      }), { removable: true }));

      var poolTitle = document.createElement('div');
      poolTitle.className = 'settings-sub';
      poolTitle.textContent = '轮换来源';
      bodyEl.appendChild(poolTitle);

      var chips = document.createElement('div');
      chips.className = 'chips';
      [
        { id: 'collection', label: '影像册' },
        { id: 'all', label: '全部影像' },
        { id: 'fav', label: '只轮换收藏' }
      ].forEach(function (p) {
        var c = document.createElement('button');
        c.type = 'button';
        c.className = 'chip' + (state.pool === p.id ? ' on' : '');
        c.innerHTML = '<span class="dot"></span>' + p.label;
        c.addEventListener('click', function (e) {
          e.stopPropagation();
          state.pool = p.id;
          write(LS.pool, p.id);
          renderBody();
        });
        chips.appendChild(c);
      });
      bodyEl.appendChild(chips);
      return;
    }

    if (state.tab === 'collection') {
      renderFlat('collection');
      return;
    }

    var kind = state.tab === 'org' ? 'org' : 'collection';
    var list = state.albums.filter(function (a) { return a.kind === kind; });
    if (!list.length) {
      setStatus('正在读取影像库…');
      return;
    }
    var intro = document.createElement('div');
    intro.className = 'wall-note';
    intro.textContent = kind === 'org'
      ? '各家天文台官方实拍，已按机构分好册，全部 1080P 以上高清图，存在本机、断网也能换。'
      : '按国家整理的夜空与天文台影像合集，用来当主页壁纸最合适。';
    bodyEl.appendChild(intro);
    bodyEl.appendChild(albumShelf(list));
  }

  function loadAlbums() {
    return fetch('/api/wall/albums', { cache: 'no-store' })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        state.albums = (d && d.albums) || [];
        if (state.tab === 'org' || state.tab === 'collection') renderBody();
        return state.albums;
      })
      .catch(function () { setStatus('读取影像库失败，请稍后重试'); });
  }

  /* ---------------------------------------------------------- 启动 */

  applyVisual();
  if (state.current && state.current.src) {
    showPhoto(state.current.src, true);
    if (window.setHomePhotoBackdrop) {
      try { window.setHomePhotoBackdrop(state.current.src); } catch (e) {}
    }
  }
  buildTabs();
  renderBody();
  loadAlbums();

  var setBtn = document.getElementById('setBtn');
  if (setBtn) {
    setBtn.addEventListener('click', function () {
      var card = document.querySelector('.settings-card');
      if (card) card.classList.add('wall-wide');
    });
  }
  var closeBtn = document.getElementById('settingsClose');
  if (closeBtn) {
    closeBtn.addEventListener('click', function () {
      var card = document.querySelector('.settings-card');
      if (card) card.classList.remove('wall-wide');
    });
  }
  var panelEl = document.getElementById('settings');
  if (panelEl) {
    panelEl.addEventListener('click', function (e) {
      if (e.target !== panelEl) return;
      var card = document.querySelector('.settings-card');
      if (card) card.classList.remove('wall-wide');
    });
  }

  /* 启动时恢复上次影像（覆盖旧的 home 照片） */
  applyVisual();
  if (state.current && state.current.src) {
    var bootSrc = state.current.src;
    try { localStorage.setItem('homePhoto', JSON.stringify({ full: bootSrc, url: bootSrc })); } catch (e) {}
    setTimeout(function () { showPhoto(bootSrc, true); }, 260);
    setTimeout(function () { showPhoto(bootSrc, true); }, 1100);
    /* 用最新版本号刷新一次，避免重排后拿到旧图 */
    if (state.current.album) {
      fetch('/api/wall/album/' + encodeURIComponent(state.current.album), { cache: 'no-store' })
        .then(function (r) { return r.json(); })
        .then(function (d) {
          var hit = (d.items || []).filter(function (x) { return x.file === state.current.file; })[0];
          if (!hit) return;
          state.current = hit;
          write(LS.cur, hit);
          try { localStorage.setItem('homePhoto', JSON.stringify({ full: hit.src, url: hit.src })); } catch (e) {}
          showPhoto(hit.src, true);
        })
        .catch(function () {});
    }
  }

  /* 供沉浸模式等外部调用 */
  window.voyagerWall = {
    next: function () { rotate('next'); },
    prev: function () { rotate('prev'); },
    open: openGallery,
    setMode: saveMode
  };
})();