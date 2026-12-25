/* ==========================================================================
   Графік відключень світла — Херсонський енерговузол
   Логіка сторінки: живий час, статуси черг, пошук адрес, режим перегляду.
   ========================================================================== */
(function () {
  'use strict';

  var DATA = JSON.parse(document.getElementById('schedule-data').textContent);

  // ------------------------------------------------------------------ хелпери
  function $(sel, root) { return (root || document).querySelector(sel); }
  function $$(sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }
  function pad(n) { return String(n).padStart(2, '0'); }
  function toMin(str) { var p = str.split(':'); return Number(p[0]) * 60 + Number(p[1]); }
  function fmt(min) {
    var m = Math.round(min) % 1440;
    if (m < 0) m += 1440;
    return pad(Math.floor(m / 60)) + ':' + pad(m % 60);
  }
  var ESC = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  function esc(s) { return String(s).replace(/[&<>"']/g, function (c) { return ESC[c]; }); }
  function normKeep(s) { return String(s).toLowerCase().replace(/[’ʼ`´]/g, "'"); }
  function norm(s) { return normKeep(String(s).replace(/\s+/g, ' ').trim()); }
  function plural(n, one, few, many) {
    var a = Math.abs(n) % 10, b = Math.abs(n) % 100;
    if (a === 1 && b !== 11) return one;
    if (a >= 2 && a <= 4 && (b < 12 || b > 14)) return few;
    return many;
  }
  function addrWord(n) { return plural(n, 'адреса', 'адреси', 'адрес'); }
  function hitWord(n) { return plural(n, 'збіг', 'збіги', 'збігів'); }
  function fmtCd(sec) {
    sec = Math.max(0, Math.floor(sec));
    var h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
    return pad(h) + ':' + pad(m) + ':' + pad(s);
  }
  function relText(mins) {
    mins = Math.max(0, Math.round(mins));
    var h = Math.floor(mins / 60), m = mins % 60;
    if (h && m) return h + ' год ' + m + ' хв';
    if (h) return h + ' год';
    return m + ' хв';
  }

  // ------------------------------------------------------------------ модель
  var queues = DATA.queues.map(function (raw) {
    var q = { n: raw.n, times: raw.times.slice(), subs: raw.subs, total: 0, ranges: [], segs: [] };
    q.ranges = raw.times.map(function (t) {
      var p = t.split('-'), a = toMin(p[0]), b0 = toMin(p[1]);
      var b = b0 <= a ? b0 + 1440 : b0;
      return { a: a, b: b, start: a % 1440, end: b % 1440, label: t.replace('-', '–'), txt: t };
    });
    q.ranges.forEach(function (r) {
      if (r.b > 1440) q.segs.push([r.a, 1440], [0, r.b - 1440]);
      else q.segs.push([r.a, r.b]);
    });
    q.subs.forEach(function (s) {
      s.count = s.groups.reduce(function (n, g) { return n + g.s.length; }, 0);
    });
    q.total = q.subs.reduce(function (n, s) { return n + s.count; }, 0);
    return q;
  });
  var byN = new Map(queues.map(function (q) { return [q.n, q]; }));
  var subsById = new Map();
  queues.forEach(function (q) { q.subs.forEach(function (s) { subsById.set(s.id, { q: q, sub: s }); }); });
  var TOTAL = queues.reduce(function (n, q) { return n + q.total; }, 0);
  var SUB_COUNT = queues.reduce(function (n, q) { return n + q.subs.length; }, 0);

  // ------------------------------------------------------------------ Telegram: планові відключення
  var TG = {};
  try { TG = JSON.parse(document.getElementById('telegram-data').textContent || '{}') || {}; } catch (e) { TG = {}; }
  var TG_FALLBACK_CHANNELS = [
    { username: 'yaroslavshanko', title: 'Шанько Ярослав - Офіційна сторінка', url: 'https://t.me/yaroslavshanko' },
    { username: 'kherson_resident_news', title: 'Херсонець 🇺🇦', url: 'https://t.me/kherson_resident_news' }
  ];
  // підтримуємо і старий формат з одним каналом (TG.channel), і новий (TG.channels)
  var tgChannels = (Array.isArray(TG.channels) && TG.channels.length ? TG.channels : (TG.channel ? [TG.channel] : TG_FALLBACK_CHANNELS)).map(function (c) {
    var u = c.username || 'yaroslavshanko';
    return { username: u, title: c.title || u, url: c.url || ('https://t.me/' + u) };
  });
  var tgByUser = {};
  tgChannels.forEach(function (c) { tgByUser[c.username] = c; });
  var tgDefaultUser = tgChannels[0].username;
  function tgCleanTitle(title) { return String(title || '').replace(' - ', ' — '); }
  function tgShortTitle(c) { return tgCleanTitle(c && c.title).split(' — ')[0] || (c && c.username) || 'Telegram'; }
  function tgOf(m) {
    return tgByUser[m.channel] || { username: m.channel || tgDefaultUser, title: m.channel || tgDefaultUser, url: 'https://t.me/' + (m.channel || tgDefaultUser) };
  }
  function tgPubMs(iso) { if (!iso) return 0; var v = Date.parse(iso); return isNaN(v) ? 0 : v; }
  var tgAll = (Array.isArray(TG.messages) ? TG.messages : []).map(function (m) {
    var em = m.kind === 'emergency';
    var a = em ? 0 : toMin(m.start || '00:00'), b = em ? 0 : toMin(m.end || '00:00');
    if (!em && b <= a) b += 1440;
    return {
      emergency: em,
      channel: m.channel || tgDefaultUser, id: m.id, url: m.url || '', date: m.date || '', start: m.start || '', end: m.end || '', a: a, b: b,
      queues: (m.queues || []).map(function (q) { return { n: Number(q.n), subs: Array.isArray(q.subs) ? q.subs.slice() : [] }; }),
      pubLabel: m.published_label || '', pubHhmm: m.published_hhmm || '', pubDate: m.published_date || '',
      pubIso: m.published_kyiv || m.published_utc || '', pubMs: tgPubMs(m.published_kyiv || m.published_utc),
      summary: m.summary || '', durationLabel: m.duration_label || '',
      durationMin: Number(m.duration_min) || 3, durationMax: Number(m.duration_max || m.duration_min) || 4
    };
  });
  var tgMessages = tgAll.filter(function (m) { return !m.emergency && m.date && m.start && m.end && m.queues.length; });
  var tgEmergency = tgAll.filter(function (m) { return m.emergency && m.date; });

  function isoParts(iso) { var p = String(iso).split('-'); return { y: Number(p[0]), m: Number(p[1]), d: Number(p[2]) }; }
  function kyivToday(d) {
    d = d || now;
    try {
      var parts = {};
      new Intl.DateTimeFormat('en-GB', { timeZone: 'Europe/Kyiv', year: 'numeric', month: '2-digit', day: '2-digit' })
        .formatToParts(d).forEach(function (x) { parts[x.type] = x.value; });
      if (parts.year && parts.month && parts.day) return parts.year + '-' + parts.month + '-' + parts.day;
    } catch (e) {}
    return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate());
  }
  function dateLabelShort(iso) { var p = isoParts(iso); return p.d + ' ' + MONTHS[p.m - 1]; }
  function dayTitle(iso) {
    var p = isoParts(iso), wd = new Date(Date.UTC(p.y, p.m - 1, p.d)).getUTCDay();
    return DAYS[wd] + ', ' + p.d + ' ' + MONTHS[p.m - 1];
  }
  function cmpMsg(a, b) { return a.date < b.date ? -1 : a.date > b.date ? 1 : (a.a - b.a) || (a.id - b.id); }
  function subsLabel(subs) {
    if (!subs || !subs.length) return 'усі підчерги';
    var by = {};
    subs.forEach(function (s) {
      var p = String(s).split('.'), k = p[0] || '?', v = parseInt(p[1], 10) || 0;
      (by[k] = by[k] || []).push(v);
    });
    var out = [];
    Object.keys(by).forEach(function (k) {
      var nums = by[k].slice().sort(function (a, b) { return a - b; }), i = 0;
      while (i < nums.length) {
        var j = i;
        while (j + 1 < nums.length && nums[j + 1] === nums[j] + 1) j++;
        if (j - i + 1 >= 3) out.push(k + '.' + nums[i] + '–' + k + '.' + nums[j]);
        else for (var z = i; z <= j; z++) out.push(k + '.' + nums[z]);
        i = j + 1;
      }
    });
    return out.join(', ');
  }
  function queueNames(nums) { return (nums.length === 1 ? 'черга ' : 'черги ') + nums.join(', '); }
  function planTime(m) { return m.start + '–' + m.end; }
  function planStatus(m, today, t) {
    if (m.date > today) return 'future';
    if (m.date < today) return 'past';
    if (t >= m.b) return 'past';
    if (t >= m.a) return 'now';
    return 'next';
  }
  function msgApplies(m, qn, sub) {
    for (var i = 0; i < m.queues.length; i++) {
      var q = m.queues[i];
      if (q.n !== qn) continue;
      if (!sub) return true;
      if (!q.subs.length || q.subs.indexOf(sub) !== -1) return true;
    }
    return false;
  }
  function isMineMsg(m) { return msgApplies(m, state.queue, state.sub); }
  function emergencyEndMs(m) {
    var pub = m.pubMs || Date.parse((m.pubDate || '') + 'T' + (m.pubHhmm || '00:00') + ':00+02:00');
    return (isNaN(pub) ? 0 : pub) + (m.durationMax || 4) * 3600000;
  }
  function emergencyActive(m, d) { d = d || now; return emergencyEndMs(m) > d.getTime(); }
  function emergencyUntilLabel(m) {
    var d = new Date(emergencyEndMs(m));
    try {
      return new Intl.DateTimeFormat('uk-UA', { timeZone: 'Europe/Kyiv', hour: '2-digit', minute: '2-digit', hour12: false }).format(d);
    } catch (e) { return pad(d.getHours()) + ':' + pad(d.getMinutes()); }
  }
  function emergencyVisible(today, d) {
    d = d || now;
    return tgEmergency.filter(function (m) { return m.date >= today || emergencyActive(m, d); });
  }
  function emergencySummaryText(m) { return m.summary || 'Частина Херсона залишається без електропостачання'; }
  function emergencyListHtml(today) {
    var list = emergencyVisible(today, now).slice().sort(function (a, b) { return (b.pubMs || 0) - (a.pubMs || 0); });
    if (!list.length) return '';
    return '<div class="emergency-list">' + list.map(function (m) {
      var active = emergencyActive(m, now);
      var ch = tgOf(m);
      var until = active ? ' · орієнтовно до ' + emergencyUntilLabel(m) : ' · орієнтовний час минув';
      return '<article class="emergency-card' + (active ? ' is-active' : '') + '">' +
        '<div class="emergency-head"><span class="emergency-ico" aria-hidden="true">⚡</span><b class="emergency-title">Аварійне відключення</b>' +
          '<span class="pstatus ' + (active ? 'is-now' : 'is-past') + '">' + (active ? 'діє зараз' : 'орієнтовно завершилось') + '</span></div>' +
        '<p class="emergency-text">' + esc(emergencySummaryText(m)) + '</p>' +
        '<p class="emergency-meta">⏱ Орієнтовно ' + esc(m.durationLabel || (m.durationMin + '–' + m.durationMax + ' години')) + until +
          ' · опубліковано ' + esc(m.pubLabel || '') + ' · <a class="pitem-link" href="' + esc(m.url) + '" target="_blank" rel="noopener">' +
          esc(tgShortTitle(ch)) + ' ↗</a></p>' +
      '</article>';
    }).join('') + '</div>';
  }
  function barSpans(m, cls, close) {
    var segs = m.b > 1440 ? [[m.a, 1440], [0, m.b - 1440]] : [[m.a, m.b]];
    return segs.map(function (sg) {
      return '<span class="' + cls + '" style="left:' + (sg[0] / 14.4).toFixed(3) + '%;width:' + ((sg[1] - sg[0]) / 14.4).toFixed(3) + '%"></span>';
    }).join('');
  }
  function planBarsForQueue(qn, today) {
    var out = '', seen = {};
    tgMessages.forEach(function (m) {
      if (m.date !== today) return;
      m.queues.forEach(function (q) {
        if (q.n !== qn) return;
        var sig = m.start + '|' + m.end + '|' + (q.subs.length ? q.subs.slice().sort().join(',') : 'all');
        if (seen[sig]) return;
        seen[sig] = true;
        out += barSpans(m, 'planbar');
      });
    });
    return out;
  }
  // ---- групування повідомлень обох каналів: однакове вікно + ті самі черги/підчерги = один запис із кількома джерелами
  function tgChannelRank(m) {
    for (var i = 0; i < tgChannels.length; i++) if (tgChannels[i].username === m.channel) return i;
    return 99;
  }
  function cmpPlanned(a, b) {
    return a.date < b.date ? -1 : a.date > b.date ? 1 : (a.a - b.a) || (tgChannelRank(a) - tgChannelRank(b)) || (a.id - b.id);
  }
  function msgQueuesKey(m) {
    return m.queues.map(function (q) { return q.n + ':' + q.subs.slice().sort().join(','); }).sort().join(';');
  }
  function planKey(m) { return m.date + '|' + m.start + '|' + m.end + '|' + msgQueuesKey(m); }
  function groupPlanned(list) {
    var map = {}, groups = [];
    list.slice().sort(cmpPlanned).forEach(function (m) {
      var k = planKey(m), g = map[k];
      if (!g) { g = { key: k, m: m, sources: [] }; map[k] = g; groups.push(g); }
      // від одного каналу беремо перше (найраніше) повідомлення про це вікно
      var seenCh = g.sources.some(function (s) { return s.channel === m.channel; });
      if (!seenCh) g.sources.push(m);
    });
    return groups;
  }
  function groupChannelNames(g) {
    var names = [];
    g.sources.forEach(function (s) {
      var n = tgShortTitle(tgOf(s));
      if (names.indexOf(n) === -1) names.push(n);
    });
    return names;
  }
  function heroPlanGroups(today) {
    return groupPlanned(tgMessages.filter(function (m) { return m.date === today && isMineMsg(m); }));
  }

  /**
   * Стан черги на хвилині t (0..1440, можна дробову).
   * Повертає { off, start, end, rem, text }, де rem — хвилин до наступної зміни стану.
   */
  function statusAt(q, t) {
    t = ((t % 1440) + 1440) % 1440;
    var i, r, inToday, inTail, used;
    for (i = 0; i < q.ranges.length; i++) {
      r = q.ranges[i];
      inToday = t >= r.a && t < r.b;
      inTail = t + 1440 >= r.a && t + 1440 < r.b;
      if (inToday || inTail) {
        used = inToday ? t : t + 1440;
        return { off: true, start: r.start, end: r.end, rem: r.b - used, text: 'без світла до ' + fmt(r.end) };
      }
    }
    var best = null;
    for (i = 0; i < q.ranges.length; i++) {
      r = q.ranges[i];
      var d = (r.a - t + 1440) % 1440;
      if (!best || d < best.rem) best = { off: false, start: r.start, end: null, rem: d, text: 'вимкнуть о ' + fmt(r.start) };
    }
    return best;
  }

  /** Скільки секунд до наступної зміни стану (для живого відліку). */
  function secondsToSwitch(q, secOfDay) {
    secOfDay = ((secOfDay % 86400) + 86400) % 86400;
    var st = statusAt(q, secOfDay / 60);
    var rem;
    if (st.off) {
      rem = st.end * 60 - secOfDay;
      if (rem <= 0) rem += 86400;
    } else {
      rem = st.start * 60 - secOfDay;
      if (rem <= 0) rem += 86400;
    }
    return rem;
  }

  // ------------------------------------------------------------------ сховище (localStorage + window.name + URL ?q=)
  // Вибір черги зберігається у трьох місцях, щоб пережити перезавантаження навіть там,
  // де localStorage недоступний або очищується (напр., вбудований перегляд файлів):
  //   1) localStorage — основне сховище браузера;
  //   2) window.name — переживає перезавантаження навіть при зміні origin;
  //   3) параметр адреси ?q=3&sub=3.2 — переживає перезавантаження і дає посилання на свою чергу.
  var NAME_PREFIX = 'powercut:';
  var store = {
    get: function (key, fallback) {
      try { var raw = localStorage.getItem(key); return raw === null ? fallback : JSON.parse(raw); }
      catch (e) { return fallback; }
    },
    set: function (key, value) {
      try { localStorage.setItem(key, JSON.stringify(value)); } catch (e) {}
    }
  };
  var namePrefs = {};
  try {
    var nraw = window.name || '';
    if (nraw.indexOf(NAME_PREFIX) === 0) {
      var nobj = JSON.parse(nraw.slice(NAME_PREFIX.length));
      if (nobj && typeof nobj === 'object') namePrefs = nobj;
    }
  } catch (e) { namePrefs = {}; }

  function readUrlChoice() {
    var out = { q: null, sub: null };
    try {
      var p = new URLSearchParams(location.search);
      out.q = p.get('q');
      out.sub = p.get('sub');
    } catch (e) {}
    return out;
  }

  var state = { queue: 1, sub: null, tab: 'my', query: '', hitsLimit: 100, preview: null, theme: null };
  var urlChoice = readUrlChoice();
  (function resolveInitialState() {
    // черга: ?q= -> localStorage -> window.name -> 1
    var qFromUrl = (urlChoice.q !== null && urlChoice.q !== '') ? Number(urlChoice.q) : NaN;
    var qFromLs = Number(store.get('powercut.queue', undefined));
    var qFromName = Number(namePrefs.queue);
    if (byN.has(qFromUrl)) state.queue = qFromUrl;
    else if (byN.has(qFromLs)) state.queue = qFromLs;
    else if (byN.has(qFromName)) state.queue = qFromName;

    // підчерга: ?sub= -> localStorage -> window.name (перше наявне джерело)
    var lsSub = store.get('powercut.sub', undefined);
    var subChoice = urlChoice.sub !== null ? urlChoice.sub : (lsSub !== undefined ? lsSub : namePrefs.sub);
    if (typeof subChoice === 'string' && subsById.has(subChoice) && subsById.get(subChoice).q.n === state.queue) state.sub = subChoice;

    var lsTab = store.get('powercut.tab', undefined);
    var tabChoice = lsTab !== undefined ? lsTab : namePrefs.tab;
    state.tab = tabChoice === 'all' ? 'all' : 'my';

    var lsTheme = store.get('powercut.theme', undefined);
    var savedTheme = lsTheme !== undefined ? lsTheme : namePrefs.theme;
    if (savedTheme === 'light' || savedTheme === 'dark') state.theme = savedTheme;
  })();

  function savePrefs() {
    store.set('powercut.queue', state.queue);
    store.set('powercut.sub', state.sub);
    store.set('powercut.tab', state.tab);
    store.set('powercut.theme', state.theme);
    try {
      namePrefs.queue = state.queue;
      namePrefs.sub = state.sub;
      namePrefs.tab = state.tab;
      namePrefs.theme = state.theme;
      window.name = NAME_PREFIX + JSON.stringify(namePrefs);
    } catch (e) {}
  }

  // оновлює ?q=...&sub=... в адресі (без перезавантаження сторінки)
  function saveUrlChoice() {
    try {
      var params = new URLSearchParams(location.search);
      params.set('q', String(state.queue));
      if (state.sub) params.set('sub', state.sub); else params.delete('sub');
      var qs = params.toString();
      var base = location.href.replace(/[?#].*$/, '');
      if (history.replaceState) history.replaceState(null, '', base + (qs ? '?' + qs : '') + (location.hash || ''));
    } catch (e) {}
  }

  // синхронізуємо сховища з початковим вибором (напр., якщо черга прийшла з посилання ?q=)
  savePrefs();
  if (urlChoice.q !== null || urlChoice.sub !== null) saveUrlChoice();

  // ------------------------------------------------------------------ DOM
  var el = {
    picker: $('#queuePicker'), subpicker: $('#subPicker'), hero: $('#hero'), chart: $('#chart'),
    tabs: $('#tabs'), tabMy: $('#tabMy'), tabAll: $('#tabAll'), tabMyQ: $('#tabMyQ'),
    toolNote: $('#toolNote'), searchSummary: $('#searchSummary'), searchCount: $('#searchCount'),
    search: $('#search'), clearBtn: $('#clearBtn'), body: $('#addressBody'),
    tip: $('#tip'), previewToggle: $('#previewToggle'), previewToggleText: $('#previewToggleText'),
    previewBar: $('#previewBar'), slider: $('#timeSlider'), previewOut: $('#previewOut'),
    toast: $('#ptoast'), toastTime: $('#toastTime'), toastReset: $('#toastReset'),
    clockHM: $('#clockHM'), clockS: $('#clockS'), clockDate: $('#clockDate')
  };

  // ------------------------------------------------------------------ час
  var now = new Date();
  function refreshNow() { now = new Date(); }
  function liveMin() {
    return now.getHours() * 60 + now.getMinutes() + now.getSeconds() / 60 + now.getMilliseconds() / 60000;
  }
  function liveSec() {
    return now.getHours() * 3600 + now.getMinutes() * 60 + now.getSeconds() + now.getMilliseconds() / 1000;
  }
  function shownMin() { return state.preview === null ? liveMin() : state.preview; }
  function curQ() { return byN.get(state.queue); }

  var DAYS = ['нд', 'пн', 'вт', 'ср', 'чт', 'пт', 'сб'];
  var MONTHS = ['січня', 'лютого', 'березня', 'квітня', 'травня', 'червня', 'липня', 'серпня', 'вересня', 'жовтня', 'листопада', 'грудня'];
  function dateLabel(d) {
    return DAYS[d.getDay()] + ', ' + d.getDate() + ' ' + MONTHS[d.getMonth()] + ' ' + d.getFullYear();
  }

  // ------------------------------------------------------------------ тема
  var darkMq = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;
  function applyTheme() {
    var dark = state.theme ? state.theme === 'dark' : !!(darkMq && darkMq.matches);
    document.documentElement.dataset.theme = dark ? 'dark' : 'light';
    var btn = $('#themeBtn');
    if (btn) btn.setAttribute('aria-label', dark ? 'Увімкнути світлу тему' : 'Увімкнути темну тему');
  }
  $('#themeBtn').addEventListener('click', function () {
    var isDark = document.documentElement.dataset.theme === 'dark';
    state.theme = isDark ? 'light' : 'dark';
    savePrefs();
    applyTheme();
  });
  if (darkMq) {
    var onScheme = function () { if (!state.theme) applyTheme(); };
    if (darkMq.addEventListener) darkMq.addEventListener('change', onScheme);
    else if (darkMq.addListener) darkMq.addListener(onScheme);
  }

  // ------------------------------------------------------------------ рендер: вибір черги
  function renderPicker() {
    var t = shownMin();
    el.picker.innerHTML = queues.map(function (q) {
      var st = statusAt(q, t);
      return '<button type="button" class="qbtn" data-q="' + q.n + '" aria-pressed="' + (q.n === state.queue) + '" aria-label="Черга ' + q.n + ': ' + esc(st.text) + '. Зробити моєю чергою">' +
        '<span class="qbtn-top"><span class="qbtn-num">' + q.n + '</span><span class="qbtn-word">черга</span></span>' +
        '<span class="qbtn-st ' + (st.off ? 'is-off' : 'is-on') + '" data-qstate="' + q.n + '"><i></i><span class="st-text">' + esc(st.text) + '</span></span>' +
      '</button>';
    }).join('');
  }

  function renderSubpicker() {
    var q = curQ();
    var pills = ['<button type="button" class="spill" data-sub="" aria-pressed="' + (state.sub === null) + '">Будь-яка</button>'];
    q.subs.forEach(function (s) {
      pills.push('<button type="button" class="spill" data-sub="' + esc(s.id) + '" aria-pressed="' + (state.sub === s.id) + '">' + esc(s.id) +
        '<small>· ' + s.count + ' ' + addrWord(s.count) + '</small></button>');
    });
    var hint = state.sub === null ? 'Не знаєте підчергу — залиште «Будь-яка»' : 'Показано лише вибрану підчергу';
    el.subpicker.innerHTML = '<span class="sub-label">Ваша підчерга:</span>' + pills.join('') + '<span class="sub-hint">' + hint + '</span>';
  }

  // ------------------------------------------------------------------ рендер: картка «Моя черга»
  function segsHtml(q) {
    return q.segs.map(function (seg) {
      var a = seg[0], b = seg[1];
      return '<span class="offseg" style="left:' + (a / 14.4).toFixed(3) + '%;width:' + ((b - a) / 14.4).toFixed(3) + '%"></span>';
    }).join('');
  }

  function winStateCls(r, t) {
    if (r.b <= 1440) {
      if (t >= r.b) return 'is-past';
      if (t >= r.a) return 'is-now';
      return 'is-next';
    }
    var end = r.b - 1440;
    if (t < end || t >= r.a) return 'is-now';
    return 'is-next';
  }

  function renderHero() {
    var q = curQ();
    var live = state.preview === null;
    var t = shownMin();
    var st = statusAt(q, t);
    var change = st.off ? st.end : st.start;
    var nextDay = (t + st.rem) >= 1440 - 1e-6;
    var cdText, pill;
    if (live) {
      cdText = fmtCd(secondsToSwitch(q, liveSec()));
      pill = st.off ? 'Зараз без світла' : 'Зараз є світло';
    } else {
      cdText = relText(st.rem);
      pill = 'О ' + fmt(t) + ' · ' + (st.off ? 'без світла' : 'є світло');
    }
    var sub = state.sub ? subsById.get(state.sub).sub : null;
    var subline = sub
      ? 'Підчерга ' + sub.id + ' · ' + sub.count + ' ' + addrWord(sub.count)
      : 'Усі підчерги · ' + q.total + ' ' + addrWord(q.total);

    var ticks = [0, 3, 6, 9, 12, 15, 18, 21, 24];
    var nowPct = (t / 14.4).toFixed(3);
    var wins = q.ranges.map(function (r) {
      var cls = winStateCls(r, t);
      var tag = cls === 'is-past' ? 'вже було' : cls === 'is-now' ? (live ? 'зараз' : 'триває') : 'далі';
      return '<li class="win ' + cls + '"><span class="win-time">' + esc(r.label) + '</span><span class="win-tag">' + tag + '</span></li>';
    }).join('');

    // планові відключення з Telegram для вибраної черги/підчерги на сьогодні (за Києвом)
    var today = kyivToday(now);
    var planGroups = heroPlanGroups(today);
    var plans = planGroups.map(function (g) { return g.m; });
    var planBars = plans.map(function (m) { return barSpans(m, 'hplanbar'); }).join('');
    var planRow = '';
    if (tgMessages.length) {
      if (!plans.length) {
        planRow = '<div class="winrow hplanrow"><span class="winlab"><i class="pdot"></i>Планові (Telegram)</span>' +
          '<span class="hplan-empty">На сьогодні для ' + (state.sub ? 'підчерги ' + esc(state.sub) : 'черги ' + q.n) + ' у каналах не повідомляли</span></div>';
      } else {
        planRow = '<div class="winrow hplanrow"><span class="winlab"><i class="pdot"></i>Планові (Telegram)</span><div class="hplans">' +
          planGroups.map(function (g) {
            var m = g.m;
            var pst = planStatus(m, today, t);
            var pcls = pst === 'now' ? 'is-now' : pst === 'past' ? 'is-past' : 'is-next';
            var ptag = pst === 'now' ? (live ? 'триває зараз' : 'триває') : pst === 'past' ? 'вже минуло' : 'заплановано';
            var names = groupChannelNames(g);
            return '<a class="hplan ' + pcls + '" href="' + esc(g.sources[0].url) + '" target="_blank" rel="noopener" title="Джерела: ' + esc(names.join(', ')) + ' · опубліковано ' + esc(g.sources[0].pubLabel) + '">' +
              '<span class="hplan-time">' + esc(planTime(m)) + '</span><span class="hplan-tag">' + ptag + '</span>' +
              (names.length > 1 ? '<span class="hplan-src">2 канали</span>' : '<span class="hplan-arrow" aria-hidden="true">↗</span>') + '</a>';
          }).join('') + '</div></div>';
      }
    }

    var activeEmerg = emergencyVisible(today, now).filter(function (m) { return emergencyActive(m, now); });
    if (activeEmerg.length) {
      var eone = activeEmerg[0];
      planRow = '<div class="hero-emergency"><span class="hero-emergency-ico" aria-hidden="true">⚡</span><span><b>' +
        esc(emergencySummaryText(eone)) + '</b> <small>орієнтовно до ' + esc(emergencyUntilLabel(eone)) + '</small>' +
        (eone.url ? ' <a href="' + esc(eone.url) + '" target="_blank" rel="noopener">джерело ↗</a>' : '') +
        (activeEmerg.length > 1 ? ' <small>+ ще ' + (activeEmerg.length - 1) + '</small>' : '') + '</span></div>' + planRow;
    }

    el.hero.className = 'hero card ' + (st.off ? 'is-off' : 'is-on') + (live ? ' is-live' : ' is-preview');
    el.hero.innerHTML =
      '<div class="hero-top">' +
        '<div class="hero-id">' +
          '<div class="hero-num" aria-hidden="true">' + q.n + '</div>' +
          '<div>' +
            '<p class="kicker">Ваша черга</p>' +
            '<h3>Черга ' + q.n + '</h3>' +
            '<p class="hero-sub">' + esc(subline) + '</p>' +
          '</div>' +
        '</div>' +
        '<div class="hero-state">' +
          '<span class="state-pill"><i></i>' + esc(pill) + '</span>' +
          '<p class="state-main"><span class="prep">до</span><span>' + fmt(change) + '</span>' + (nextDay ? '<span class="nextday">завтра</span>' : '') + '</p>' +
          '<p class="state-foot"><span>' + (st.off ? 'Світло з’явиться через' : 'Світло вимкнуть через') + '</span><b class="countdown" id="cdVal">' + esc(cdText) + '</b></p>' +
        '</div>' +
      '</div>' +
      '<div class="hero-tl">' +
        '<div class="htrack-wrap">' +
          '<div class="htrack" role="img" aria-label="Доба черги ' + q.n + ': без світла ' + esc(q.ranges.map(function (r) { return r.label; }).join(', ')) + '">' +
            segsHtml(q) + '<span class="grid"></span>' +
          '</div>' +
          '<span class="hnow" data-now-line data-t="' + fmt(Math.floor(t)) + '" style="left:' + nowPct + '%"></span>' + planBars +
        '</div>' +
        '<div class="hticks" aria-hidden="true">' + ticks.map(function (h) {
          return '<span style="left:' + (h / 24 * 100).toFixed(4) + '%">' + pad(h) + '</span>';
        }).join('') + '</div>' +
      '</div>' +
      '<div class="winrow">' +
        '<span class="winlab">Вікна на сьогодні</span>' +
        '<ul class="windows">' + wins + '</ul>' +
      '</div>' + planRow;
  }

  // ------------------------------------------------------------------ рендер: шкала всіх черг
  function renderChart() {
    hideHover();
    var t = shownMin();
    var today = kyivToday(now);
    var lp = $('#legendPlan');
    if (lp) lp.hidden = tgMessages.length === 0;
    var ticks = [0, 3, 6, 9, 12, 15, 18, 21, 24];
    var lab = 'Черга %n: %s. Зробити моєю чергою';
    var html = '<div class="ruler" aria-hidden="true"><span></span><div class="ruler-track">' + ticks.map(function (h) {
      return '<span class="' + (h % 6 === 0 ? 'major' : 'minor') + '" style="left:' + (h / 24 * 100).toFixed(4) + '%">' + pad(h) + '</span>';
    }).join('') + '</div></div><div class="rows">';
    queues.forEach(function (q) {
      var st = statusAt(q, t);
      var sel = q.n === state.queue;
      html += '<button type="button" class="qrow" data-q="' + q.n + '" aria-pressed="' + sel + '" aria-label="' + esc(lab.replace('%n', q.n).replace('%s', st.text)) + '">' +
        '<span class="qlab"><span class="qname">Черга ' + q.n + (sel ? '<span class="qyours">ваша</span>' : '') + '</span>' +
          '<span class="qstat ' + (st.off ? 'is-off' : 'is-on') + '" data-qstate="' + q.n + '"><i></i><span class="st-text">' + esc(st.text) + '</span></span></span>' +
        '<span class="qtrack-area"><span class="qtrack">' + segsHtml(q) + '<span class="grid"></span></span>' +
          '<span class="now" data-now-line style="left:' + (t / 14.4).toFixed(3) + '%"></span>' + planBarsForQueue(q.n, today) +
          '<span class="hoverline" hidden></span></span>' +
      '</button>';
    });
    html += '</div>';
    el.chart.innerHTML = html;
  }

  // ------------------------------------------------------------------ рендер: адреси
  var PIN_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 21s7-5.6 7-11.3A7 7 0 0 0 5 9.7C5 15.4 12 21 12 21z"/><circle cx="12" cy="9.7" r="2.4"/></svg>';
  var CHEV_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>';

  function subCard(q, s, opts) {
    var groups = s.groups.map(function (g) {
      return '<div class="group">' +
        (g.d ? '<h4 class="ghead">' + PIN_SVG + esc(g.d) + '<span class="gcount">' + g.s.length + ' ' + addrWord(g.s.length) + '</span></h4>' : '') +
        '<ul class="addr">' + g.s.map(function (x) { return '<li>' + esc(x) + '</li>'; }).join('') + '</ul>' +
      '</div>';
    }).join('');
    return '<section class="subcard' + (opts.picked ? ' is-picked' : '') + '" id="sub-' + esc(s.id.replace('.', '-')) + '">' +
      '<div class="subhead"><span class="subbadge">Підчерга ' + esc(s.id) + '</span><span class="subcount">' + s.count + ' ' + addrWord(s.count) + '</span>' +
        (opts.pick ? '<button type="button" class="ghost-btn pick-sub" data-pick-sub="' + esc(s.id) + '">Це моя підчерга</button>' : '') +
      '</div>' + groups + '</section>';
  }

  function qAcc(q) {
    var mine = q.n === state.queue;
    return '<details class="qacc' + (mine ? ' is-mine' : '') + '" data-q="' + q.n + '"' + (mine ? ' open' : '') + '>' +
      '<summary>' +
        '<span class="acc-num" aria-hidden="true">' + q.n + '</span>' +
        '<span class="acc-main"><b>Черга ' + q.n + (mine ? '<em>ваша</em>' : '') + '</b><span class="acc-times">' +
          q.ranges.map(function (r) { return esc(r.label); }).join(' · ') + '</span></span>' +
        '<span class="acc-count">' + q.total + ' ' + addrWord(q.total) + '</span>' +
        '<span class="acc-chev" aria-hidden="true">' + CHEV_SVG + '</span>' +
      '</summary>' +
      '<div class="acc-body">' + q.subs.map(function (s) { return subCard(q, s, { pick: false, picked: false }); }).join('') + '</div>' +
    '</details>';
  }

  function highlight(text, nq) {
    var hay = normKeep(text);
    var i = hay.indexOf(nq);
    if (i < 0) return esc(text);
    return esc(text.slice(0, i)) + '<mark>' + esc(text.slice(i, i + nq.length)) + '</mark>' + esc(text.slice(i + nq.length));
  }

  function renderSearch(nq, rawDisplay) {
    var hits = [];
    queues.forEach(function (q) {
      q.subs.forEach(function (s) {
        s.groups.forEach(function (g) {
          var headingHit = g.d ? norm(g.d).indexOf(nq) !== -1 : false;
          g.s.forEach(function (entry) {
            if (norm(entry).indexOf(nq) !== -1 || headingHit) hits.push({ q: q, s: s, g: g, entry: entry });
          });
        });
      });
    });
    var total = hits.length;
    if (!total) {
      el.searchCount.innerHTML = 'За запитом «' + esc(rawDisplay) + '» нічого не знайдено';
      el.body.innerHTML = '<div class="empty"><b>Нічого не знайдено</b>Перевірте написання або спробуйте коротшу частину назви — наприклад, «Перекоп» замість «Перекопська 146». У графіку вулиці часто записані зі старими назвами в дужках.</div>';
      return;
    }
    el.searchCount.innerHTML = 'Знайдено <b>' + total + '</b> ' + hitWord(total) + ' за запитом «' + esc(rawDisplay) + '»';
    var shown = hits.slice(0, state.hitsLimit);
    var html = '<div class="hits">' + shown.map(function (h) {
      return '<button type="button" class="hit" data-hit-q="' + h.q.n + '" data-hit-sub="' + esc(h.s.id) + '" aria-label="Черга ' + h.q.n + ', підчерга ' + esc(h.s.id) + ': ' + esc(h.entry) + '. Показати графік черги">' +
        '<span class="hit-addr">' + highlight(h.entry, nq) + '</span>' +
        '<span class="hit-meta"><span class="qtag">Черга ' + h.q.n + '</span><span>Підчерга ' + esc(h.s.id) + (h.g.d ? ' · ' + esc(h.g.d) : '') + '</span></span>' +
        '<span class="hit-times">' + h.q.ranges.map(function (r) { return esc(r.label); }).join(' · ') + '</span>' +
      '</button>';
    }).join('') + '</div>';
    if (total > shown.length) {
      html += '<div class="more-wrap"><button type="button" class="ghost-btn" data-action="more">Показати ще ' + Math.min(150, total - shown.length) + '</button>' +
        '<span class="more-note">Показано ' + shown.length + ' із ' + total + '</span></div>';
    } else if (total > 8) {
      html += '<div class="more-wrap"><span class="more-note">Показано всі ' + total + ' ' + hitWord(total) + '</span></div>';
    }
    el.body.innerHTML = html;
  }

  function renderAddresses() {
    var raw = state.query;
    var nq = norm(raw);
    if (nq) { renderSearch(nq, raw.trim()); return; }
    var q = curQ();
    if (state.tab === 'all') { el.body.innerHTML = queues.map(qAcc).join(''); return; }
    if (state.sub) {
      var s = subsById.get(state.sub).sub;
      el.body.innerHTML = '<div class="filternote"><span>Показано лише підчергу <b>' + esc(s.id) + '</b> черги ' + q.n + ' — ' + s.count + ' ' + addrWord(s.count) + '.</span>' +
        '<button type="button" class="linkbtn" data-action="clear-sub">Показати всі підчерги черги ' + q.n + '</button></div>' +
        subCard(q, s, { pick: false, picked: true });
    } else {
      el.body.innerHTML = q.subs.map(function (sub) { return subCard(q, sub, { pick: true, picked: false }); }).join('');
    }
  }

  function updateToolbar() {
    var hasQuery = state.query.trim().length > 0;
    el.tabMy.setAttribute('aria-selected', String(state.tab === 'my'));
    el.tabAll.setAttribute('aria-selected', String(state.tab === 'all'));
    el.tabMyQ.textContent = String(state.queue);
    el.tabs.hidden = hasQuery;
    el.toolNote.hidden = hasQuery;
    el.searchSummary.hidden = !hasQuery;
    el.clearBtn.hidden = state.query.length === 0;
    if (!hasQuery) {
      el.toolNote.textContent = 'Усього ' + TOTAL + ' ' + addrWord(TOTAL) + ' у ' + SUB_COUNT + ' підчергах';
    }
  }

  // ------------------------------------------------------------------ рендер: планові відключення (Telegram)
  function pitemHtml(g, opts) {
    var m = g.m, sources = g.sources;
    var st = opts.archive ? 'past' : planStatus(m, opts.today, opts.t);
    var mine = msgApplies(m, state.queue, state.sub);
    var qhtml = m.queues.map(function (q) {
      var qmine = msgApplies({ queues: [q] }, state.queue, state.sub);
      var sub = subsLabel(q.subs);
      return '<span class="pq' + (qmine ? ' is-mine' : '') + '" title="Черга ' + q.n + ', підчерги: ' + esc(sub) + '"><b>Черга ' + q.n + '</b>' +
        (qmine ? '<em>ваша</em>' : '') + '<small>' + esc(sub) + '</small></span>';
    }).join('');
    var tag = '', tagCls = '';
    if (!opts.archive) {
      if (st === 'now') { tag = opts.live ? 'триває зараз' : 'триває'; tagCls = 'is-now'; }
      else if (st === 'past') { tag = 'вже минуло'; tagCls = 'is-past'; }
      else if (st === 'future') { var p = isoParts(m.date); tag = 'на ' + pad(p.d) + '.' + pad(p.m); tagCls = 'is-next'; }
      else { tag = 'заплановано'; tagCls = 'is-next'; }
    }
    var stateCls = opts.archive ? 'is-arch' : ('is-' + (st === 'now' ? 'now' : st === 'past' ? 'past' : 'next'));

    // джерела: якщо однакове вікно опублікували обидва канали — на одній картці просто показуються обидва звичайні бейджі
    var multi = sources.length > 1;
    var badges = sources.map(function (src) {
      var ch = tgOf(src);
      return '<span class="psrc" title="' + esc(tgCleanTitle(ch.title)) +
        (multi ? ' · підтверджено обома каналами' : '') + ' · опубліковано ' + esc(src.pubLabel) + '">' + esc(tgShortTitle(ch)) + '</span>';
    }).join('');
    // найраніша публікація (хто першим повідомив)
    var earliest = sources.slice().sort(function (a, b) {
      var ka = (a.pubDate || '') + ' ' + (a.pubHhmm || ''), kb = (b.pubDate || '') + ' ' + (b.pubHhmm || '');
      return ka < kb ? -1 : ka > kb ? 1 : 0;
    })[0];
    var pubTitle = sources.map(function (s) { return tgShortTitle(tgOf(s)) + ' — ' + s.pubLabel; }).join('; ');
    var linksHtml;
    if (multi) {
      linksHtml = '<span class="pitem-links">' + sources.map(function (src) {
        var ch = tgOf(src);
        return '<a class="pitem-link" href="' + esc(src.url) + '" target="_blank" rel="noopener" title="Пост «' + esc(tgCleanTitle(ch.title)) + '» від ' + esc(src.pubLabel) + '">' + esc(tgShortTitle(ch)) + ' ↗</a>';
      }).join('') + '</span>';
    } else {
      linksHtml = '<a class="pitem-link" href="' + esc(m.url) + '" target="_blank" rel="noopener">Повідомлення в Telegram ↗</a>';
    }
    return '<article class="pitem ' + stateCls + (mine ? ' is-mine' : '') + '">' +
      '<div class="pitem-head"><span class="pitem-time">' + esc(planTime(m)) + '</span>' +
        (opts.archive ? '' : '<span class="pstatus ' + tagCls + '">' + tag + '</span>') + '</div>' +
      '<div class="pitem-queues">' + qhtml + '</div>' +
      '<div class="pitem-foot"><div class="pitem-meta">' + badges +
        '<span class="pitem-pub" title="' + esc(pubTitle) + '">Опубліковано ' + esc(earliest.pubLabel) + '</span></div>' +
        linksHtml + '</div>' +
    '</article>';
  }

  function renderPlanned() {
    var bodyEl = $('#planBody'), dateEl = $('#planDate'), updEl = $('#planUpdated');
    if (updEl) updEl.textContent = TG.fetched_label ? 'Оновлено ' + TG.fetched_label : 'Дані ще не оновлювалися';
    if (!bodyEl) return;
    var today = kyivToday(now);
    var live = state.preview === null;
    var t = shownMin();
    if (!tgMessages.length && !tgEmergency.length) {
      if (dateEl) dateEl.textContent = 'Планові відключення';
      bodyEl.innerHTML = '<div class="plan-empty"><b>Даних поки немає</b><span>Моніторинг каналів ще не додав жодного повідомлення про планові відключення.</span></div>';
      return;
    }
    // однакові вікна з обох каналів обʼєднуються в одну картку (всередині — обидва джерела)
    var upcomingMsgs = tgMessages.filter(function (m) { return m.date >= today; });
    var upcomingGroups = groupPlanned(upcomingMsgs);
    var pastGroups = groupPlanned(tgMessages.filter(function (m) { return m.date < today; }));
    if (dateEl) dateEl.textContent = 'Сьогодні, ' + dateLabelShort(today);
    var prevArc = bodyEl.querySelector('#planArchive');
    var arcOpen = prevArc ? prevArc.open : null;

    var html = emergencyListHtml(today);
    if (upcomingGroups.length) {
      var activeGroups = groupPlanned(tgMessages.filter(function (m) { return m.date === today && planStatus(m, today, t) === 'now'; }));
      if (activeGroups.length) {
        var parts = activeGroups.map(function (g) {
          var m = g.m, qs = m.queues.map(function (q) { return q.n; });
          var names = groupChannelNames(g);
          return '<b>' + esc(planTime(m)) + '</b> — ' + esc(queueNames(qs)) + ' до ' + fmt(m.b % 1440) +
            (msgApplies(m, state.queue, state.sub) ? ' <span class="plan-alert-mine">· ваша черга</span>' : '') +
            (names.length > 1 ? ' <span class="plan-alert-src">· обидва канали: ' + esc(names.join(', ')) + '</span>' : '');
        });
        html += '<div class="plan-alert"><i></i><span>' + (live ? 'Зараз триває' : 'О ' + fmt(t) + ' триває') +
          ' планове відключення: ' + parts.join('; ') + '</span></div>';
      }
      html += '<div class="plist">' + upcomingGroups.map(function (g) {
        return pitemHtml(g, { today: today, t: t, live: live, archive: false });
      }).join('') + '</div>';
    } else {
      html += '<div class="plan-empty"><b>На сьогодні повідомлень про планові відключення ще немає</b>' +
        '<span>Останнє оновлення даних: ' + esc(TG.fetched_label || '—') + '. Нижче — повідомлення за попередні дні.</span></div>';
    }
    if (pastGroups.length) {
      var dates = [];
      pastGroups.forEach(function (g) { if (dates.indexOf(g.m.date) === -1) dates.push(g.m.date); });
      dates.sort().reverse();
      var arch = dates.map(function (d) {
        var list = pastGroups.filter(function (g) { return g.m.date === d; });
        return '<div class="pday"><h4 class="pday-title">' + esc(dayTitle(d)) + '<span>' + list.length + ' ' +
          plural(list.length, 'вікно', 'вікна', 'вікон') + '</span></h4>' +
          '<div class="plist">' + list.map(function (g) { return pitemHtml(g, { today: today, t: t, live: live, archive: true }); }).join('') + '</div></div>';
      }).join('');
      var isOpen = arcOpen === null ? !upcomingGroups.length : arcOpen;
      html += '<details class="plan-archive" id="planArchive"' + (isOpen ? ' open' : '') + '><summary>Попередні дні' +
        '<span class="parc-count">' + pastGroups.length + ' ' + plural(pastGroups.length, 'вікно', 'вікна', 'вікон') + ' · ' +
        dates.length + ' ' + plural(dates.length, 'день', 'дні', 'днів') + '</span>' +
        '<span class="parc-chev" aria-hidden="true">' + CHEV_SVG + '</span></summary>' +
        '<div class="plan-archive-body">' + arch + '</div></details>';
    }
    bodyEl.innerHTML = html;
  }

  function planSignature() {
    var today = kyivToday(now);
    var t = shownMin();
    var parts = [today, state.preview === null ? 'L' : 'P' + state.preview, state.queue, state.sub || '',
      tgMessages.length, tgEmergency.length, TG.fetched_label || ''];
    tgMessages.forEach(function (m) {
      if (m.date >= today) parts.push(m.id + ':' + planStatus(m, today, t));
    });
    tgEmergency.forEach(function (m) {
      if (m.date >= today || emergencyActive(m, now)) parts.push('e' + m.id + ':' + (emergencyActive(m, now) ? 1 : 0));
    });
    return parts.join('|');
  }

  function heroSig(t) {
    var q = curQ(), st = statusAt(q, t), change = st.off ? st.end : st.start;
    var nextDay = (t + st.rem) >= 1440 - 1e-6;
    var wins = q.ranges.map(function (r) { return winStateCls(r, t); }).join(',');
    var today = kyivToday(now);
    var plans = heroPlanGroups(today).map(function (g) { return g.key + ':' + planStatus(g.m, today, t) + ':' + g.sources.length; }).join(',');
    var emerg = emergencyVisible(today, now).map(function (m) { return m.id + ':' + (emergencyActive(m, now) ? 1 : 0); }).join(',');
    return [today, state.queue, state.sub || '', st.off ? 1 : 0, fmt(change), nextDay ? 1 : 0, fmt(Math.floor(t)), wins, plans, tgMessages.length, emerg].join('|');
  }

  // ------------------------------------------------------------------ дії
  var lastHeroSig = null, lastPlanSig = null, lastChartDay = null;

  function setSub(id) {
    var valid = (id && subsById.has(id) && subsById.get(id).q.n === state.queue) ? id : null;
    if (state.sub === valid) return;
    state.sub = valid;
    savePrefs();
    saveUrlChoice();
    renderSubpicker(); renderHero(); renderPlanned(); renderAddresses();
    lastHeroSig = null; lastPlanSig = planSignature();
  }

  function selectQueue(n, sub) {
    if (!byN.has(n)) return;
    state.queue = n;
    state.sub = (sub && subsById.has(sub) && subsById.get(sub).q.n === n) ? sub : null;
    savePrefs();
    saveUrlChoice();
    renderPicker(); renderSubpicker(); renderHero(); renderChart(); renderPlanned(); renderAddresses(); updateToolbar();
    lastHeroSig = null; lastPlanSig = planSignature();
  }

  function clearSearch() {
    if (el.search.value) el.search.value = '';
    state.query = '';
    state.hitsLimit = 100;
    updateToolbar();
    renderAddresses();
  }

  function goToHit(qn, subId) {
    clearTimeout(searchTimer);
    state.tab = 'my';
    state.query = '';
    state.hitsLimit = 100;
    if (el.search.value) el.search.value = '';
    selectQueue(qn, subId);
    var target = document.getElementById('my');
    if (target && target.scrollIntoView) target.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  // ------------------------------------------------------------------ події: вибір черги
  el.picker.addEventListener('click', function (e) {
    var b = e.target.closest('.qbtn');
    if (b) selectQueue(Number(b.dataset.q), null);
  });
  el.subpicker.addEventListener('click', function (e) {
    var b = e.target.closest('.spill');
    if (b) setSub(b.dataset.sub || null);
  });

  // ------------------------------------------------------------------ події: шкала
  var hoverLine = null;
  function hideHover() {
    el.tip.hidden = true;
    el.tip.classList.remove('is-below');
    if (hoverLine) { hoverLine.hidden = true; hoverLine = null; }
  }
  el.chart.addEventListener('pointermove', function (e) {
    if (e.pointerType === 'touch') { hideHover(); return; }
    var row = e.target.closest ? e.target.closest('.qrow') : null;
    if (!row) { hideHover(); return; }
    var track = row.querySelector('.qtrack');
    var r = track.getBoundingClientRect();
    if (e.clientX < r.left - 2 || e.clientX > r.right + 2) { hideHover(); return; }
    var frac = Math.min(1, Math.max(0, (e.clientX - r.left) / r.width));
    var min = Math.min(1439, Math.floor(frac * 1440));
    var q = byN.get(Number(row.dataset.q));
    var st = statusAt(q, min);
    var hl = row.querySelector('.hoverline');
    if (hoverLine && hoverLine !== hl) hoverLine.hidden = true;
    hoverLine = hl;
    hl.hidden = false;
    hl.style.left = (min / 14.4) + '%';
    var today = kyivToday(now);
    var planLines = [];
    groupPlanned(tgMessages.filter(function (m) { return m.date === today; })).forEach(function (g) {
      var m = g.m;
      var inside = (min >= m.a && min < Math.min(m.b, 1440)) || (m.b > 1440 && min < m.b - 1440);
      if (!inside) return;
      var names = groupChannelNames(g);
      m.queues.forEach(function (qq) {
        if (qq.n !== q.n) return;
        planLines.push('<span class="tip-plan">● планове: ' + esc(planTime(m)) + ' (' + esc(subsLabel(qq.subs)) + ')' +
          (names.length > 1 ? ' · обидва канали' : '') + '</span>');
      });
    });
    el.tip.innerHTML = '<b>' + fmt(min) + '</b> · Черга ' + q.n + '<br><span>' +
      (st.off ? 'без світла · до ' + fmt(st.end) : 'світло є · вимкнуть о ' + fmt(st.start)) + '</span>' +
      (planLines.length ? '<br>' + planLines.join('<br>') : '');
    el.tip.hidden = false;
    var tw = el.tip.offsetWidth, th = el.tip.offsetHeight;
    var x = Math.min(window.innerWidth - tw / 2 - 8, Math.max(tw / 2 + 8, e.clientX));
    var y = r.top - 10, below = false;
    if (y - th < 8) { y = r.bottom + 10; below = true; }
    el.tip.classList.toggle('is-below', below);
    el.tip.style.left = x + 'px';
    el.tip.style.top = y + 'px';
  });
  el.chart.addEventListener('pointerleave', hideHover);
  el.chart.addEventListener('pointercancel', hideHover);
  el.chart.addEventListener('click', function (e) {
    var row = e.target.closest('.qrow');
    if (!row) return;
    var n = Number(row.dataset.q);
    if (n !== state.queue) selectQueue(n, null);
  });

  // ------------------------------------------------------------------ події: вкладки, пошук, адреси
  el.tabs.addEventListener('click', function (e) {
    var b = e.target.closest('.tab');
    if (!b) return;
    state.tab = b.dataset.tab === 'all' ? 'all' : 'my';
    savePrefs();
    state.hitsLimit = 100;
    updateToolbar();
    renderAddresses();
  });

  var searchTimer = 0;
  el.search.addEventListener('input', function () {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(function () {
      state.query = el.search.value;
      state.hitsLimit = 100;
      updateToolbar();
      renderAddresses();
    }, 90);
  });
  el.search.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && el.search.value) { e.preventDefault(); clearSearch(); }
  });
  el.clearBtn.addEventListener('click', function () { clearSearch(); el.search.focus(); });

  el.body.addEventListener('click', function (e) {
    var pick = e.target.closest('[data-pick-sub]');
    if (pick) { setSub(pick.dataset.pickSub); return; }
    var hit = e.target.closest('.hit');
    if (hit) { goToHit(Number(hit.dataset.hitQ), hit.dataset.hitSub); }
  });

  document.addEventListener('click', function (e) {
    var a = e.target.closest('[data-action]');
    if (!a) return;
    var act = a.dataset.action;
    if (act === 'cancel-search') { clearSearch(); el.search.focus(); }
    else if (act === 'more') { state.hitsLimit += 150; renderAddresses(); }
    else if (act === 'clear-sub') { setSub(null); }
  });

  // ------------------------------------------------------------------ режим перегляду іншого часу
  function syncPreviewUI() {
    var on = state.preview !== null;
    el.previewToggle.setAttribute('aria-pressed', String(on));
    el.previewToggleText.textContent = on ? 'Повернутися до зараз' : 'Подивитися на інший час';
    el.previewBar.hidden = !on;
    el.toast.hidden = !on;
    if (on) {
      el.slider.value = String(state.preview);
      el.previewOut.textContent = fmt(state.preview);
      el.toastTime.textContent = fmt(state.preview);
    }
  }
  function setPreview(minutes) {
    state.preview = minutes === null ? null : Math.max(0, Math.min(1439, Math.round(minutes)));
    syncPreviewUI();
    renderPicker(); renderHero(); renderChart(); renderPlanned();
    lastHeroSig = null; lastPlanSig = planSignature();
  }
  el.previewToggle.addEventListener('click', function () {
    if (state.preview === null) { refreshNow(); setPreview(Math.round(liveMin())); }
    else setPreview(null);
  });
  el.slider.addEventListener('input', function () {
    state.preview = Number(el.slider.value);
    el.previewOut.textContent = fmt(state.preview);
    el.toastTime.textContent = fmt(state.preview);
    renderPicker(); renderHero(); renderChart(); renderPlanned();
    lastHeroSig = null; lastPlanSig = planSignature();
  });
  el.toastReset.addEventListener('click', function () { setPreview(null); });

  // ------------------------------------------------------------------ живий час
  function tick() {
    refreshNow();
    el.clockHM.textContent = pad(now.getHours()) + ':' + pad(now.getMinutes());
    el.clockS.textContent = pad(now.getSeconds());
    el.clockDate.textContent = dateLabel(now);
    if (state.preview !== null) return;

    var t = liveMin();
    $$('[data-now-line]').forEach(function (line) { line.style.left = (t / 14.4).toFixed(3) + '%'; });
    queues.forEach(function (q) {
      var st = statusAt(q, t);
      $$('[data-qstate="' + q.n + '"]').forEach(function (w) {
        w.classList.toggle('is-off', st.off);
        w.classList.toggle('is-on', !st.off);
        var tx = w.querySelector('.st-text');
        if (tx && tx.textContent !== st.text) tx.textContent = st.text;
      });
    });

    // зміна дня за Києвом — перемальовуємо сині смужки планових відключень
    var today = kyivToday(now);
    if (today !== lastChartDay) { lastChartDay = today; renderChart(); }
    // статуси планових вікон (заплановано / триває / вже минуло) змінюються рідко
    var ps = planSignature();
    if (ps !== lastPlanSig) { lastPlanSig = ps; renderPlanned(); }
    // картку «Моя черга» перемальовуємо лише при структурних змінах,
    // а щосекунди оновлюємо тільки відлік (щоб не заважати клікам по посиланнях)
    var hs = heroSig(t);
    if (hs !== lastHeroSig) {
      lastHeroSig = hs;
      renderHero();
    } else {
      var cd = $('#cdVal');
      if (cd) {
        var txt = fmtCd(secondsToSwitch(curQ(), liveSec()));
        if (cd.textContent !== txt) cd.textContent = txt;
      }
    }
  }

  // ------------------------------------------------------------------ старт
  function init() {
    applyTheme();
    var meta = DATA.meta || {};
    if (meta.updated_short) $('#metaUpdated').textContent = 'Оновлено ' + meta.updated_short;
    $('#metaCounts').textContent = queues.length + ' черг · ' + SUB_COUNT + ' підчерг · ' + TOTAL + ' ' + addrWord(TOTAL);
    var tgLinksHtml = tgChannels.map(function (c) {
      return '<a class="inline-link" href="' + esc(c.url) + '" target="_blank" rel="noopener">@' + esc(c.username) + '</a>';
    }).join(', ');
    $('#footSource').innerHTML = 'Джерело графіка: PDF «' + esc(DATA.title) + '» — файл <b>' + esc(DATA.source) + '</b> (Telegram Desktop, збережено ' +
      esc(meta.updated_label || meta.updated_short || '') + '). Адреси в списках відсортовано за абеткою. Планові відключення — з Telegram-каналів ' + tgLinksHtml + '.';
    var linksEl = $('#tgChannelLinks');
    if (linksEl) {
      linksEl.innerHTML = tgChannels.map(function (c) {
        return '<a class="inline-link" href="' + esc(c.url) + '" target="_blank" rel="noopener">«' + esc(tgCleanTitle(c.title)) + '»</a>';
      }).join(' та ');
    }
    var btnsEl = $('#tgChannelBtns');
    if (btnsEl) {
      var tgSvg = '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M21.5 3.3 2.9 10.6c-1 .4-1 1.8.1 2.2l5.1 1.7 2 6.2c.3.9 1.4 1.1 2 .4l2.8-3.1 5.1 3.8c.8.6 1.9.1 2.1-.9l3-15.6c.2-1.1-.8-2-1.6-2zM9.7 14.3l-.3 4.1-1.5-4.6 9.1-5.9-7.3 6.4z"/></svg>';
      btnsEl.innerHTML = tgChannels.map(function (c) {
        return '<a class="ghost-btn plan-ch-btn" href="' + esc(c.url) + '" target="_blank" rel="noopener" title="Telegram-канал «' + esc(tgCleanTitle(c.title)) + '»">' + tgSvg + esc(tgShortTitle(c)) + '</a>';
      }).join('');
    }
    var lp = $('#legendPlan');
    if (lp) lp.hidden = tgMessages.length === 0;

    el.search.value = '';
    refreshNow();
    syncPreviewUI();
    renderPicker(); renderSubpicker(); renderHero(); renderChart(); renderPlanned(); updateToolbar(); renderAddresses();
    lastChartDay = kyivToday(now);
    lastPlanSig = planSignature();
    lastHeroSig = heroSig(liveMin());
    tick();
    setInterval(tick, 1000);
    document.addEventListener('visibilitychange', function () { if (!document.hidden) tick(); });
  }

  init();
})();
