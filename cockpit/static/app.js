/* 群益 API 看盤儀表板（星系小教室示範版）前端 */
(function () {
  'use strict';
  var $ = function (s) { return document.querySelector(s); };
  var $$ = function (s) { return Array.prototype.slice.call(document.querySelectorAll(s)); };
  var S = { since: 0, first: true, sel: null, view: 'k', res: '1', style: null, tab: 'main', invKind: 'stock',
            rules: [], rulesDirty: false, sounds: {}, files: [], last: {}, st: null, chartAt: 0, newsCode: null,
            pl: [], logSince: 0, logRows: [], addKind: 'stock', ord: null };

  function post(url, body) {
    return fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Token': window.TOKEN },
                        body: JSON.stringify(body || {}) })
      .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || r.status); return j; }); });
  }
  function getJ(url) { return fetch(url).then(function (r) { return r.json(); }); }
  function fmt(x, nd) {
    if (x === null || x === undefined || isNaN(x)) return '—';
    if (nd === undefined) nd = Math.abs(x) >= 1000 || Number.isInteger(x) ? 0 : 2;
    return Number(x).toLocaleString('zh-TW', { minimumFractionDigits: nd, maximumFractionDigits: nd });
  }
  function pct(x) { return x == null || isNaN(x) ? '—' : (x > 0 ? '+' : '') + x.toFixed(2) + '%'; }
  function cls(x) { return x > 0 ? 'up' : x < 0 ? 'down' : ''; }
  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]; }); }
  function kindOf(c) { return c.indexOf(',') >= 0 ? 'os' : /\.US$/.test(c) ? 'cfd' : 'tw'; }
  function isFut(c) { return kindOf(c) === 'tw' && /^[A-Z]{2,3}\d{2}$/.test(c); }
  function q(c) { return (S.st && S.st.all_quotes[c]) || {}; }

  /* ---------------- 聲音 ---------------- */
  var AC = null, MG = null;
  var PREF = Object.assign({ vol: 1, rep: 1, bigSize: 1, bigSec: 12 }, JSON.parse(localStorage.getItem('dashPref') || '{}'));
  function savePref() { localStorage.setItem('dashPref', JSON.stringify(PREF)); }
  function ac() {
    if (!AC) { AC = new (window.AudioContext || window.webkitAudioContext)(); MG = AC.createGain(); MG.connect(AC.destination); }
    MG.gain.value = PREF.vol;                 // 音量：0～4 倍
    if (AC.state === 'suspended') AC.resume(); return AC;
  }
  function tone(f, t0, dur, type, vol) {
    var c = ac(), o = c.createOscillator(), g = c.createGain();
    o.type = type || 'sine'; o.frequency.value = f;
    g.gain.setValueAtTime(0.0001, c.currentTime + t0);
    g.gain.exponentialRampToValueAtTime(vol || 0.3, c.currentTime + t0 + 0.01);
    g.gain.exponentialRampToValueAtTime(0.0001, c.currentTime + t0 + dur);
    o.connect(g); g.connect(MG); o.start(c.currentTime + t0); o.stop(c.currentTime + t0 + dur + 0.05);
  }
  function noise(t0, dur, vol) {
    var c = ac(), n = c.sampleRate * dur, b = c.createBuffer(1, n, c.sampleRate), d = b.getChannelData(0);
    for (var i = 0; i < n; i++) d[i] = (Math.random() * 2 - 1) * Math.pow(1 - i / n, 3);
    var s = c.createBufferSource(), g = c.createGain(), f = c.createBiquadFilter();
    f.type = 'highpass'; f.frequency.value = 3000; g.gain.value = vol || 0.3;
    s.buffer = b; s.connect(f); f.connect(g); g.connect(MG); s.start(c.currentTime + t0);
  }
  function speak(text) {
    if (!window.speechSynthesis) return;
    var u = new SpeechSynthesisUtterance(text); u.lang = 'zh-TW'; u.rate = 1.05; u.volume = Math.min(1, PREF.vol);
    var v = speechSynthesis.getVoices().filter(function (x) { return /zh[-_]TW/i.test(x.lang); })[0];
    if (v) u.voice = v;
    speechSynthesis.cancel(); speechSynthesis.speak(u);
  }
  var SOUND = {
    attention: function (ev) { [0, 0.18, 0.36].forEach(function (t) { tone(1320, t, 0.13, 'square', 0.18); }); setTimeout(function () { speak('注意，' + (ev ? ev.title : '')); }, 650); },
    cash: function () { noise(0, 0.12, 0.35); tone(2093, 0.12, 0.9, 'triangle', 0.35); tone(2637, 0.14, 0.8, 'sine', 0.2);
      [0.45, 0.55, 0.62].forEach(function (t) { tone(3200 + Math.random() * 800, t, 0.08, 'sine', 0.12); }); },
    dingdong: function () { tone(988, 0, 0.6, 'sine', 0.35); tone(784, 0.45, 0.9, 'sine', 0.35); },
    speak: function (ev) { speak(ev ? (ev.label + '，' + ev.title + '，' + ev.detail) : '這是唸出文字的測試'); },
    none: function () {}
  };
  function play1(key, ev) {
    try {
      if (key && key.indexOf('file:') === 0) {
        var au = new Audio('/sounds/' + encodeURIComponent(key.slice(5)));
        if (PREF.vol > 1) { var c = ac(), src = c.createMediaElementSource(au); src.connect(MG); } else au.volume = PREF.vol;
        au.play(); return;
      }
      ac(); (SOUND[key] || SOUND.attention)(ev);
    } catch (e) { console.warn(e); }
  }
  function play(key, ev) {      // 響幾次：每次間隔 1.6 秒；唸文字只在第一次唸
    var n = key === 'speak' ? 1 : (+PREF.rep || 1);
    for (var i = 0; i < n; i++) setTimeout(play1.bind(null, key, i ? null : ev), i * 1600);
  }
  $('#soundBtn').onclick = function () { ac(); this.textContent = '🔊 聲音已啟用'; play('dingdong'); };

  /* ---------------- 大字 ---------------- */
  var bigTimer = null, bigEv = null;
  function canOrder(c) { return c && kindOf(c) === 'tw' && c !== 'TSEA' && c !== 'OTCA'; }
  function showBig(ev) {
    bigEv = ev;
    $('#bigLabel').textContent = ev.label + (ev.test ? '（測試）' : '');
    $('#bigTitle').textContent = ev.title; $('#bigDetail').textContent = ev.detail; $('#bigTime').textContent = ev.ts;
    var ok = canOrder(ev.code);
    $('#bigOrder').disabled = !ok;
    $('#bigOrderNote').textContent = ok ? '「下單進場」會帶你到下單區（還是要你自己按買進／賣出、再確認送出）' : '這個商品在示範裡不能下單（只接國內股票、期貨）';
    $('.big-card').style.zoom = PREF.bigSize; $('.big-card').style.maxWidth = (90 / PREF.bigSize).toFixed(1) + 'vw';
    $('#big').classList.remove('hidden');
    clearTimeout(bigTimer); if (+PREF.bigSec) bigTimer = setTimeout(hideBig, PREF.bigSec * 1000);
  }
  function hideBig() { $('#big').classList.add('hidden'); }
  $('#bigClose').onclick = hideBig; $('#big').onclick = function (e) { if (e.target.id === 'big') hideBig(); };
  $('#bigOrder').onclick = function () {
    var c = bigEv && bigEv.code; hideBig(); if (!canOrder(c)) return;
    if (S.tab !== 'main') $$('#tabs button')[0].click();
    if (S.st.watch.indexOf(c) < 0) saveWatch(S.st.watch.concat([c]), c); else selectCode(c);
    var card = $('.card.order'); card.classList.remove('pulse'); void card.offsetWidth; card.classList.add('pulse');
    card.scrollIntoView({ behavior: 'smooth', block: 'center' }); setTimeout(function () { $('#ordQty').focus(); $('#ordQty').select(); }, 400);
  };

  /* ---------------- 登入（證券期貨、美股 CFD） ---------------- */
  $('#loginForm').onsubmit = function (e) {
    e.preventDefault(); ac();
    $('#loginErr').textContent = ''; $('#loginBtn').disabled = true; $('#loginBtn').textContent = '登入中…';
    post('/api/login', { id: $('#uid').value, password: $('#pwd').value, remember: $('#remember').checked })
      .then(function () { $('#pwd').value = ''; })
      .catch(function (er) { $('#loginErr').textContent = er.message; })
      .then(function () { $('#loginBtn').disabled = false; $('#loginBtn').textContent = '登入'; });
  };
  $('#logoutBtn').onclick = function () {
    var forget = confirm('登出群益證券期貨。\n\n要不要一起清掉「儲存的帳密」？\n按「確定」= 清掉；按「取消」= 保留帳密只登出。');
    post('/api/logout', { forget: forget }).then(function () { $('#status').textContent = '登出中…程式重開後會回到登入畫面'; });
  };
  $('#cfdBtn').onclick = function () {
    var c = S.st && S.st.cfd;
    if (c && c.logged_in) {
      var forget = confirm('登出美股 CFD（登出後 3 分鐘內不能再登入）。\n\n要不要一起清掉儲存的 CFD 帳密？\n確定 = 清掉；取消 = 保留');
      post('/api/cfd_logout', { forget: forget });
      return;
    }
    if (c && !c.need_login) { alert('美股 CFD：' + (c.status || '連線中') + '，請稍等'); return; }
    $('#cfdErr').textContent = (c && c.error) || ''; $('#cfdLogin').classList.remove('hidden');
  };
  $('#cfdCancel').onclick = function () { $('#cfdLogin').classList.add('hidden'); };
  $('#cfdForm').onsubmit = function (e) {
    e.preventDefault();
    post('/api/cfd_login', { id: $('#cfdUid').value, password: $('#cfdPwd').value, remember: $('#cfdRemember').checked })
      .then(function () { $('#cfdPwd').value = ''; $('#cfdLogin').classList.add('hidden'); })
      .catch(function (er) { $('#cfdErr').textContent = er.message; });
  };

  /* ---------------- 分頁、短打長打 ---------------- */
  $('#tabs').onclick = function (e) {
    var t = e.target.closest('button'); if (!t) return;
    S.tab = t.getAttribute('data-tab');
    $$('#tabs button').forEach(function (b) { b.classList.toggle('on', b === t); });
    $$('.tab').forEach(function (m) { m.classList.toggle('hidden', m.id !== 'tab-' + S.tab); });
    if (S.tab === 'log') loadLogs(true);
    if (S.tab === 'main') setTimeout(loadChart.bind(null, true), 50);
  };
  function setStyle(s, save) {
    if (S.style === s) return;
    S.style = s; document.body.classList.toggle('long', s === 'long');
    $$('#styleSeg button').forEach(function (b) { b.classList.toggle('on', b.getAttribute('data-style') === s); });
    if (s === 'long') { S.view = 'k'; S.res = 'D'; } else { S.res = '1'; }
    syncSegs(); if (save) post('/api/style', { style: s });
    loadChart(true);
  }
  $('#styleSeg').onclick = function (e) { var s = e.target.getAttribute('data-style'); if (s) setStyle(s, true); };

  /* ---------------- 輪詢 ---------------- */
  function poll() {
    getJ('/api/state?since=' + S.since).then(render)
      .catch(function () { $('#status').textContent = '連不到儀表板程式（黑色視窗關掉了？程式重開中？）'; $('#status').className = 'status bad'; })
      .then(function () { setTimeout(poll, 1000); });
  }

  document.addEventListener('click', function (e) {
    if (e.target && e.target.id === 'demoAuto') {
      ac(); post('/api/demo_auto', { on: !(S.st && S.st.demo_auto) });
      return;
    }
    if (e.target && e.target.id === 'demoNext') {
      alert('下一步（連真的群益）：\n\n1. 關掉這個模擬模式的黑色視窗\n2. 雙擊專案資料夾裡的「0_測試群益報價.bat」\n3. 登入、看四檔報價有沒有在跳\n4. 通過後按測試頁上的「下一步：開啟交易駕駛艙」\n\n還沒裝群益 API 元件的話，先照 GitHub 的「AI帶做說明」第 6 步。');
    }
  });

  function render(st) {
    S.st = st;
    var demo = st.mode === 'demo';
    $('#modeBadge').classList.toggle('hidden', !demo);
    $('#demoTools').classList.toggle('hidden', !demo);
    if (demo) { $('#demoAuto').textContent = st.demo_auto ? '⏸ 自動示範警示：開' : '▶ 自動示範警示：關'; $('#demoAuto').classList.toggle('primary', !!st.demo_auto); }
    $('#loginMode').textContent = demo ? '模擬模式：不會連群益，輸入任何字都能登入，帳密不會存。' : '用你的群益帳號登入（跟策略王同一組）。';
    $('#loginGuide').textContent = demo
      ? '看完模擬模式的下一步：關掉黑色視窗 → 雙擊「0_測試群益報價.bat」，用真帳號確認報價會跳。'
      : '建議先用「0_測試群益報價.bat」確認報價會跳；在那裡勾過「儲存」，這裡會自動登入。';
    $('#remember').parentNode.classList.toggle('hidden', demo);
    $('#cfdRemember').parentNode.classList.toggle('hidden', demo);
    $('#login').classList.toggle('hidden', !st.need_login);
    if (st.need_login && st.status.error) $('#loginErr').textContent = st.status.text + '：' + st.status.error;
    $('#status').textContent = st.status.text + (st.status.error && !st.need_login ? '｜' + st.status.error : '');
    $('#status').className = 'status' + (st.status.ok === false ? ' bad' : '');
    $('#uidMask').textContent = st.uid || '';
    ['stock', 'fut', 'os', 'cfd'].forEach(function (k) { var l = st.lights[k], el = $('#L_' + k); el.className = 'light ' + l.level; el.title = l.text; });
    $('#cfdBtn').textContent = st.cfd.logged_in ? '登出美股 CFD' : '登入美股 CFD';
    if (S.style === null) setStyle(st.style || 'short', false);
    S.sounds = st.sounds;
    renderWatch(st); renderInv(st); renderOrder(); renderThermo(); renderIntl(st); renderOrders(st);
    var rj = JSON.stringify(st.alerts) + Object.keys(st.sounds).join() + S.files.join();
    if (!S.rulesDirty && rj !== S.rulesJson) {
      S.rulesJson = rj;
      S.rules = st.alerts.map(function (a) { var b = Object.assign({}, a); delete b.desc; delete b.label; return b; }); renderRules();
    }
    renderNotifyState(st.notify);
    var nw = st.alerts_new || [];
    if (nw.length) { S.since = nw[nw.length - 1].id; if (!S.first) nw.forEach(function (ev) { if (ev.big) showBig(ev); play(ev.sound, ev); }); }
    if (S.first) { fillOrderCfg(st.order_cfg); }
    S.first = false;
    renderAlertLog(st.alerts_recent || []);
    $('#reconn').innerHTML = '自動重連次數：國內 <b>' + st.reconnects.tw + '</b>　海期 <b>' + st.reconnects.os + '</b>　美股 CFD <b>' + st.reconnects.cfd + '</b>';
    if (!S.sel && st.quotes.length) selectCode(st.quotes[0].code);
    else if (S.sel && st.logged_in && S.tab === 'main') liveChart();
  }

  /* ---------------- 自選 ---------------- */
  var SRC = { os: '海期', cfd: 'CFD' };
  function renderWatch(st) {
    var got = {}; st.quotes.forEach(function (x) { got[x.code] = x; });
    setHTML('#watchTbl tbody', st.watch.map(function (c) {
      var x = got[c] || { code: c }, k = kindOf(c);
      var old = S.last[c], fl = old !== undefined && x.last !== undefined && old !== x.last ? ' flash' : '';
      S.last[c] = x.last;
      return '<tr data-c="' + esc(c) + '" class="' + (c === S.sel ? 'sel' : '') + '"><td>' + esc(c.replace(/\.US$/, '').replace(/^\w+,/, '')) +
        (SRC[k] ? '<span class="src">' + SRC[k] + '</span>' : '') + '</td><td>' + esc(x.name || '') +
        '</td><td class="r ' + cls(x.chg) + fl + '">' + fmt(x.last) + '</td><td class="r ' + cls(x.chg) + '">' + (x.chg > 0 ? '▲' : x.chg < 0 ? '▼' : '') + fmt(x.chg == null ? null : Math.abs(x.chg)) +
        '</td><td class="r ' + cls(x.chg) + '">' + pct(x.pct) + '</td><td class="r">' + (k === 'cfd' ? '' : fmt(x.vol, 0)) +
        '</td><td class="x" data-del="' + esc(c) + '" title="移除">×</td></tr>';
    }).join(''));
  }
  function setHTML(sel, h) { var el = $(sel); if (el._h !== h) { el._h = h; el.innerHTML = h; } }
  $('#watchTbl tbody').onmousedown = function (e) {  // 表格每秒重畫，用 mousedown 才不會漏掉點擊
    var d = e.target.getAttribute('data-del');
    if (d) { e.stopPropagation(); saveWatch(S.st.watch.filter(function (c) { return c !== d; })); return; }
    var tr = e.target.closest('tr'); if (tr) selectCode(tr.getAttribute('data-c'));
  };
  function saveWatch(list, sel) {
    return post('/api/watch', { codes: list }).then(function () { if (sel) setTimeout(function () { selectCode(sel); }, 1200); })
      .catch(function (er) { alert(er.message); });
  }
  function addCode(c) { c = (c || '').trim().toUpperCase(); if (!c) return; if (S.st.watch.indexOf(c) < 0) saveWatch(S.st.watch.concat([c]), c); else selectCode(c); }
  $('#addToggle').onclick = function () { $('#addBox').classList.toggle('hidden'); };
  $('#addKind').onclick = function (e) {
    var k = e.target.getAttribute('data-k'); if (!k) return; S.addKind = k;
    $$('#addKind button').forEach(function (b) { b.classList.toggle('on', b === e.target); });
    $('#addStock').classList.toggle('hidden', k !== 'stock'); $('#addFut').classList.toggle('hidden', k !== 'fut');
    $('#addOs').classList.toggle('hidden', k !== 'os'); $('#addCfd').classList.toggle('hidden', k !== 'cfd');
    if (k === 'fut' && !$('#futRoot').options.length) loadMonths('TX', true);
  };
  function loadMonths(root, fillRoots) {
    getJ('/api/futmonths?root=' + encodeURIComponent(root)).then(function (j) {
      if (j.error) { alert(j.error); return; }
      if (fillRoots) $('#futRoot').innerHTML = j.roots.map(function (r) { return '<option value="' + r[0] + '">' + r[1] + '（' + r[0] + '）</option>'; }).join('');
      $('#futMonth').innerHTML = j.months.map(function (m) { return '<option value="' + m.code + '">' + m.label + '　' + m.code + '</option>'; }).join('');
    });
  }
  $('#futRoot').onchange = function () { $('#futRootOther').value = ''; loadMonths(this.value); };
  $('#futRootOther').onchange = function () { if (this.value) loadMonths(this.value.toUpperCase()); };
  $('#addStockBtn').onclick = function () { addCode($('#addCode').value); $('#addCode').value = ''; };
  $('#addCode').onkeydown = function (e) { if (e.key === 'Enter') $('#addStockBtn').click(); };
  $('#addFutBtn').onclick = function () { addCode($('#futMonth').value); };
  $('#addOsBtn').onclick = function () { addCode($('#osCode').value); };
  $('#addCfdBtn').onclick = function () { var c = $('#cfdCode').value.trim().toUpperCase(); if (c) addCode(/\.US$/.test(c) ? c : c + '.US'); $('#cfdCode').value = ''; };

  /* ---------------- 圖表：K 線＋分時 ---------------- */
  var LC = window.LightweightCharts, CK = null, CI = null, SK = {}, SI = {};
  var BASEOPT = { autoSize: true, layout: { background: { color: '#161b24' }, textColor: '#8a93a6', fontFamily: 'Microsoft JhengHei' },
    grid: { vertLines: { color: '#1e2532' }, horzLines: { color: '#1e2532' } },
    timeScale: { timeVisible: true, secondsVisible: false, borderColor: '#262d3a' }, rightPriceScale: { borderColor: '#262d3a' },
    crosshair: { mode: 0 }, localization: { locale: 'zh-TW' } };
  var LINE = { lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false };
  function mkDiv(id) { var d = document.createElement('div'); d.id = id; d.style.height = '100%'; $('#chartBox').appendChild(d); return d; }
  function buildCharts() {
    CK = LC.createChart(mkDiv('ck'), BASEOPT);
    SK.k = CK.addSeries(LC.CandlestickSeries, { upColor: '#ff4d6a', downColor: '#22c993', borderVisible: false, wickUpColor: '#ff4d6a', wickDownColor: '#22c993' });
    SK.ma1 = CK.addSeries(LC.LineSeries, Object.assign({ color: '#f5c542' }, LINE));
    SK.ma2 = CK.addSeries(LC.LineSeries, Object.assign({ color: '#38d6ff' }, LINE));
    SK.vol = CK.addSeries(LC.HistogramSeries, { priceFormat: { type: 'volume' }, priceLineVisible: false, lastValueVisible: false }, 1);
    try { CK.panes()[1].setHeight(80); } catch (e) { /* 舊版 */ }
    CI = LC.createChart(mkDiv('ci'), BASEOPT);
    SI.p = CI.addSeries(LC.LineSeries, { color: '#e6e9ef', lineWidth: 2, priceLineVisible: false });
    SI.avg = CI.addSeries(LC.LineSeries, Object.assign({ color: '#f5c542', lineStyle: 2 }, LINE));
    SI.vol = CI.addSeries(LC.HistogramSeries, { priceFormat: { type: 'volume' }, priceLineVisible: false, lastValueVisible: false, color: 'rgba(56,214,255,.45)' }, 1);
    try { CI.panes()[1].setHeight(70); } catch (e) { /* 舊版 */ }
  }
  function sma(bars, n) {
    var out = [], sum = 0;
    for (var i = 0; i < bars.length; i++) { sum += bars[i].c; if (i >= n) sum -= bars[i - n].c; if (i >= n - 1) out.push({ time: bars[i].time, value: sum / n }); }
    return out;
  }
  function syncSegs() {
    $$('#viewSeg button').forEach(function (b) { b.classList.toggle('on', b.getAttribute('data-v') === S.view); });
    $$('#resSeg button').forEach(function (b) { b.classList.toggle('on', b.getAttribute('data-res') === S.res); });
    $('#resSeg').classList.toggle('hidden', S.view === 'intra');
  }
  function maPair() { return S.style === 'long' ? [20, 60] : [5, 20]; }
  function clearPL() { S.pl.forEach(function (x) { try { x[0].removePriceLine(x[1]); } catch (e) { /* 已移除 */ } }); S.pl = []; }
  function addPL(series, price, color, title, style) {
    if (!price) return; S.pl.push([series, series.createPriceLine({ price: price, color: color, lineWidth: 1, lineStyle: style == null ? 2 : style, axisLabelVisible: true, title: title })]);
  }
  function stopLines(series) {
    var sp = S.st && S.st.stops[S.sel]; if (!sp) return;
    addPL(series, sp.cost, '#8a93a6', '成本', 1); addPL(series, sp.stop, '#22c993', '停損', 0); addPL(series, sp.target, '#ff4d6a', '停利', 0);
  }
  function loadChart(fit) {
    var code = S.sel; if (!code || !LC) return;
    if (!CK) buildCharts();
    $('#ck').style.display = S.view === 'k' ? '' : 'none'; $('#ci').style.display = S.view === 'intra' ? '' : 'none';
    S.chartAt = Date.now();
    var nm = q(code).name || '';
    if (S.view === 'intra') {
      getJ('/api/intraday?code=' + encodeURIComponent(code)).then(function (j) {
        if (code !== S.sel || S.view !== 'intra') return;
        SI.p.setData(j.rows.map(function (r) { return { time: r.time, value: r.p }; }));
        SI.avg.setData(j.rows.map(function (r) { return { time: r.time, value: r.avg }; }));
        SI.vol.setData(j.rows.map(function (r) { return { time: r.time, value: r.v }; }));
        clearPL(); addPL(SI.p, j.ref, '#8a93a6', '平盤'); addPL(SI.p, j.open, '#38d6ff', '開盤'); stopLines(SI.p);
        afterChart(SI.p, j.rows.map(function (r) { return r.time; }));
        if (fit) CI.timeScale().fitContent();
        $('#chartTitle').textContent = '分時　' + code + ' ' + (j.name || nm);
        $('#legend').innerHTML = '<b style="color:#e6e9ef">成交價</b> <b style="color:#f5c542">均價</b> <b style="color:#38d6ff">開盤</b> <b style="color:#8a93a6">平盤</b>';
        $('#chartNote').textContent = '這一盤從 ' + j.start_text + ' 開始（期貨日盤 08:45、夜盤 15:00；股票 09:00）' + (j.rows.length ? '' : '　還沒有資料') +
          (j.src === 'bars' ? '　（用 1 分 K 收盤畫，均價為估算）' : '');
      }).catch(function () { /* 重開中 */ });
      return;
    }
    var res = S.res;
    getJ('/api/bars?code=' + encodeURIComponent(code) + '&res=' + res + '&days=' + marksDays()).then(function (j) {
      if (code !== S.sel || res !== S.res || S.view !== 'k') return;
      var bars = j.bars || [], mp = maPair();
      SK.k.setData(bars.map(function (b) { return { time: b.time, open: b.o, high: b.h, low: b.l, close: b.c }; }));
      SK.vol.setData(bars.map(function (b) { return { time: b.time, value: b.v || 0, color: b.c >= b.o ? 'rgba(255,77,106,.5)' : 'rgba(34,201,147,.5)' }; }));
      SK.ma1.setData(sma(bars, mp[0])); SK.ma2.setData(sma(bars, mp[1]));
      clearPL(); stopLines(SK.k); afterChart(SK.k, bars.map(function (b) { return b.time; }));
      if (fit) {
        var n = res === 'D' ? 120 : 150;
        if (bars.length > n) CK.timeScale().setVisibleLogicalRange({ from: bars.length - n, to: bars.length + 3 }); else CK.timeScale().fitContent();
      }
      $('#chartTitle').textContent = 'K 線　' + code + ' ' + nm + (bars.length ? '' : '（沒有資料）');
      $('#legend').innerHTML = '<b style="color:#f5c542">MA' + mp[0] + '</b> <b style="color:#38d6ff">MA' + mp[1] + '</b>';
      $('#chartNote').textContent = j.note || (res === 'D' ? '日 K：回補一年' : '已回補最近幾天的 1 分 K，接著用即時報價續畫');
    }).catch(function () { /* 重開中 */ });
  }
  function liveChart() { var gap = S.view === 'intra' ? 3000 : S.res === 'D' ? 30000 : 3000; if (Date.now() - S.chartAt > gap) loadChart(false); }
  function selectCode(c) {
    if (!c) return;
    S.sel = c; S.ord = null;
    post('/api/focus', { code: c }).catch(function () {});
    $$('#watchTbl tbody tr').forEach(function (tr) { tr.classList.toggle('sel', tr.getAttribute('data-c') === c); });
    loadChart(true); loadTicks(); loadNews(); renderOrder(); renderThermo();
  }
  $('#resSeg').onclick = function (e) { var r = e.target.getAttribute('data-res'); if (!r) return; S.res = r; syncSegs(); loadChart(true); };
  $('#viewSeg').onclick = function (e) { var v = e.target.getAttribute('data-v'); if (!v) return; S.view = v; syncSegs(); loadChart(true); };

  /* 大盤、櫃買 分時 */
  var IX = [];
  function loadIndex() {
    if (!LC || S.tab !== 'main') return;
    ['TSEA', 'OTCA'].forEach(function (c, i) {
      if (!IX[i]) {
        var ch = LC.createChart($('#idxBox' + i), Object.assign({}, BASEOPT, { rightPriceScale: { borderColor: '#262d3a', scaleMargins: { top: .1, bottom: .1 } }, handleScroll: false, handleScale: false }));
        IX[i] = { ch: ch, p: ch.addSeries(LC.LineSeries, { color: '#e6e9ef', lineWidth: 1, priceLineVisible: false }),
                  a: ch.addSeries(LC.LineSeries, Object.assign({ color: '#f5c542', lineStyle: 2 }, LINE)), pl: null };
      }
      getJ('/api/intraday?code=' + c).then(function (j) {
        var o = IX[i];
        o.p.setData(j.rows.map(function (r) { return { time: r.time, value: r.p }; }));
        o.a.setData(j.rows.map(function (r) { return { time: r.time, value: r.avg }; }));
        if (o.pl) o.p.removePriceLine(o.pl);
        o.pl = j.ref ? o.p.createPriceLine({ price: j.ref, color: '#8a93a6', lineWidth: 1, lineStyle: 2, axisLabelVisible: false, title: '平盤' }) : null;
        o.ch.timeScale().fitContent();
        var x = q(c);
        $('#idxH' + i).innerHTML = (i ? '櫃買指數' : '加權指數') + '　<b class="' + cls(x.pct) + '">' + fmt(x.last, 2) + '　' + pct(x.pct) + '</b>';
      }).catch(function () {});
    });
  }

  /* ---------------- 成交明細 ---------------- */
  function loadTicks() {
    if (!S.sel || S.style === 'long' || S.tab !== 'main') return;
    var code = S.sel;
    getJ('/api/ticks?code=' + encodeURIComponent(code)).then(function (j) {
      if (code !== S.sel) return;
      $('#ticksCode').textContent = code;
      $('#tickTbl tbody').innerHTML = j.ticks.map(function (t) {
        return '<tr><td>' + t.t + '</td><td class="r ' + (t.s === 'B' ? 'up' : t.s === 'S' ? 'down' : '') + '">' + fmt(t.p) + '</td><td class="r">' + fmt(t.q, 0) + '</td></tr>';
      }).join('');
      $('#ticksNote').textContent = j.note || (j.ticks.length ? '紅＝外盤（買方主動）、綠＝內盤' : '還沒有成交（非交易時段或剛開盤）');
    }).catch(function () {});
  }

  /* ---------------- 新聞跑馬燈 ---------------- */
  function loadNews(force) {
    var code = S.sel; if (!code) return;
    if (!force && S.newsCode === code) return;
    S.newsCode = code;
    getJ('/api/news?code=' + encodeURIComponent(code)).then(function (j) {
      if (code !== S.sel) return;
      var h = [];
      function a(it, tag, c) {
        if (!it) return;
        h.push('<a href="' + esc(it.link) + '" target="_blank" rel="noopener noreferrer"><span class="k ' + c + '">' + esc(tag) + '</span>' + esc(it.title) + '<span class="tm">' + esc(it.time) + '</span></a>');
      }
      a(j.latest, '即時新聞', '');
      a(j.related, '相關：' + (q(code).name || code), 'rel');
      if (!j.related) h.push('<span class="muted">目前沒有跟 ' + esc(q(code).name || code) + ' 相關的新聞</span>');
      $('#tickerIn').innerHTML = h.join('') || '<span class="muted">抓不到新聞</span>';
    }).catch(function () { $('#tickerIn').textContent = '新聞抓取失敗'; });
  }

  /* ---------------- 庫存 ---------------- */
  function renderInv(st) {
    var h;
    if (S.invKind === 'stock') {
      var rows = st.inv_stock || [];
      h = '<table class="tbl"><thead><tr><th>代碼</th><th>名稱</th><th class="r">股數</th><th class="r">現價</th><th class="r">今日損益</th><th></th></tr></thead><tbody>' +
        rows.map(function (r) {
          return '<tr class="inv-row' + (r.code === S.sel ? ' sel' : '') + '" data-c="' + esc(r.code) + '"><td>' + esc(r.code) + '</td><td>' + esc(r.name) + (r.kind && r.kind !== '現股' ? ' <span class="muted tiny">' + esc(r.kind) + '</span>' : '') +
            (st.stops[r.code] ? ' <span title="已設停損停利">🎯</span>' : '') + '</td><td class="r">' + fmt(r.qty, 0) +
            '</td><td class="r ' + cls(r.last - r.ref) + '">' + fmt(r.last) + '</td><td class="r ' + cls(r.day_pnl) + '">' + fmt(r.day_pnl, 0) +
            '</td><td><button class="ghost btn-stop" data-stop="' + esc(r.code) + '" data-cost="' + (r.cost || r.last || '') + '" data-side="多">停損停利</button></td></tr>';
        }).join('') + '</tbody></table>';
      if (!rows.length) h += '<p class="muted">沒有股票庫存' + (st.inv_at ? '' : '（查詢中…）') + '</p>';
    } else {
      var fr = st.inv_fut || [];
      h = '<table class="tbl"><thead><tr><th>商品</th><th>方向</th><th class="r">口數</th><th class="r">均價</th><th class="r">現價</th><th class="r">損益</th><th></th></tr></thead><tbody>' +
        fr.map(function (r) {
          var c = r.qcode || r.code;
          return '<tr class="inv-row' + (c === S.sel ? ' sel' : '') + '" data-c="' + esc(c) + '"><td>' + esc(r.name) + (st.stops[c] ? ' 🎯' : '') + ' <span class="muted tiny">' + esc(r.code) + '</span></td><td class="' + (r.side === '多' ? 'up' : 'down') + '">' + r.side + '</td><td class="r">' + r.qty +
            '</td><td class="r">' + fmt(r.avg) + '</td><td class="r">' + fmt(r.last) + '</td><td class="r ' + cls(r.pnl) + '">' + fmt(r.pnl, 0) +
            '</td><td><button class="ghost btn-stop" data-stop="' + esc(c) + '" data-cost="' + (r.avg || '') + '" data-side="' + r.side + '">停損停利</button></td></tr>';
        }).join('') + '</tbody></table>';
      if (!fr.length) h += '<p class="muted">沒有期貨未平倉' + (st.inv_at ? '' : '（查詢中…）') + '</p>';
    }
    setHTML('#invBody', h);
    $('#invMsg').textContent = (st.inv_msg ? st.inv_msg + '　' : '') + (st.inv_at ? '更新 ' + new Date(st.inv_at * 1000).toLocaleTimeString('zh-TW', { hour12: false }) + '（每分鐘自動更新）　點一列看線圖' : '');
  }
  $('#invBody').onmousedown = function (e) {
    var b = e.target.closest('[data-stop]');
    if (b) { openStop(b.getAttribute('data-stop'), b.getAttribute('data-cost'), b.getAttribute('data-side')); return; }
    var tr = e.target.closest('tr[data-c]'); if (tr) selectCode(tr.getAttribute('data-c'));
  };
  $('#invSeg').onclick = function (e) {
    var k = e.target.getAttribute('data-k'); if (!k) return;
    S.invKind = k; this.querySelectorAll('button').forEach(function (b) { b.classList.toggle('on', b === e.target); });
    if (S.st) renderInv(S.st);
  };
  $('#invRefresh').onclick = function () { post('/api/inventory'); };

  /* ---------------- 停損停利＋溫度計 ---------------- */
  var stopCode = null;
  function rrText() {
    var c = parseFloat($('#stopCost').value), s = parseFloat($('#stopStop').value), t = parseFloat($('#stopTarget').value);
    if (!(c && s && t)) return '賺賠比：—';
    var risk = Math.abs(c - s), rew = Math.abs(t - c);
    return '賺賠比 ' + (risk ? (rew / risk).toFixed(2) : '—') + ' : 1　（可能賺 ' + fmt(rew) + '／可能賠 ' + fmt(risk) + ' 點）';
  }
  function openStop(code, cost, side) {
    stopCode = code; var sp = S.st.stops[code] || {};
    $('#stopCode').textContent = code + ' ' + (q(code).name || '');
    $('#stopSide').value = sp.side || side || '多';
    $('#stopCost').value = sp.cost || (cost ? (+cost).toFixed(2).replace(/\.?0+$/, '') : '');
    $('#stopStop').value = sp.stop || ''; $('#stopTarget').value = sp.target || '';
    $('#stopErr').textContent = ''; $('#stopRR').textContent = rrText();
    $('#stopDlg').classList.remove('hidden');
  }
  ['#stopCost', '#stopStop', '#stopTarget'].forEach(function (s) { $(s).oninput = function () { $('#stopRR').textContent = rrText(); }; });
  $('#stopCancel').onclick = function () { $('#stopDlg').classList.add('hidden'); };
  $('#stopSave').onclick = function () {
    post('/api/stops', { code: stopCode, side: $('#stopSide').value, cost: $('#stopCost').value, stop: $('#stopStop').value, target: $('#stopTarget').value })
      .then(function () { $('#stopDlg').classList.add('hidden'); if (stopCode !== S.sel) selectCode(stopCode); else setTimeout(loadChart.bind(null, false), 1200); })
      .catch(function (er) { $('#stopErr').textContent = er.message; });
  };
  $('#stopClear').onclick = function () { post('/api/stops', { code: stopCode, clear: 1 }).then(function () { $('#stopDlg').classList.add('hidden'); setTimeout(loadChart.bind(null, false), 1200); }); };
  function renderThermo() {
    var sp = S.st && S.sel && S.st.stops[S.sel], last = q(S.sel || '').last;
    if (!sp || !sp.stop || !sp.target) { $('#thermo').classList.add('hidden'); return; }
    $('#thermo').classList.remove('hidden');
    var lo = sp.stop, hi = sp.target, pos = last ? (last - lo) / (hi - lo) : 0.5;     // 0 = 停損、1 = 停利（空單也一樣，因為停損在上面）
    pos = Math.max(0, Math.min(1, pos));
    $('#thermoMark').style.left = 'calc(' + (pos * 100).toFixed(1) + '% - 2px)';
    var toT = last ? Math.abs(hi - last) / last * 100 : null, toS = last ? Math.abs(last - lo) / last * 100 : null;
    $('#thermoTitle').innerHTML = '<b>' + esc(S.sel) + '</b> ' + sp.side + '單　' + (pos >= 0.5 ? '靠近<b class="up">停利</b>' : '靠近<b class="down">停損</b>') + '　（' + (pos * 100).toFixed(0) + '%）';
    var c = sp.cost, rr = c ? Math.abs(hi - c) / Math.abs(c - lo) : null;
    $('#thermoRR').textContent = rr ? '賺賠比 ' + rr.toFixed(2) + ' : 1' : '';
    $('#thermoStop').innerHTML = '停損 <b>' + fmt(lo) + '</b>（還差 ' + (toS == null ? '—' : toS.toFixed(2) + '%') + '）';
    $('#thermoNow').innerHTML = '現價 <b>' + fmt(last) + '</b>';
    $('#thermoTarget').innerHTML = '停利 <b>' + fmt(hi) + '</b>（還差 ' + (toT == null ? '—' : toT.toFixed(2) + '%') + '）';
  }

  /* ---------------- 下單 ---------------- */
  function renderOrder() {
    if (!S.st) return;
    var c = S.sel || '', x = q(c), tw = kindOf(c) === 'tw' && c !== 'TSEA' && c !== 'OTCA', fut = isFut(c), cfg = S.st.order_cfg;
    $('#ordCode').textContent = c || '—'; $('#ordName').textContent = x.name || '';
    $('#ordBid').textContent = fmt(x.bid); $('#ordAsk').textContent = fmt(x.ask);
    $('#ordUnit').textContent = fut ? '（口，單筆上限 ' + cfg.max_fut + '）' : '（張，單筆上限 ' + cfg.max_stock + '）';
    var accs = S.st.accounts[fut ? 'fut' : 'stock'] || [], key = (fut ? 'f' : 's') + accs.join();
    if ($('#ordAcc').getAttribute('data-k') !== key) {
      $('#ordAcc').innerHTML = accs.map(function (a, i) { return '<option value="' + i + '">' + esc(a) + '</option>'; }).join('') || '<option value="-1">沒有' + (fut ? '期貨' : '證券') + '帳號</option>';
      $('#ordAcc').setAttribute('data-k', key);
    }
    var ok = tw && accs.length;
    $('#buyBtn').disabled = $('#sellBtn').disabled = !ok;
    var band = $('#ordPtype').value === 'BAND';
    $('#buyBtn').textContent = '買進' + (band && x.ask ? ' ' + fmt(x.ask) : '');
    $('#sellBtn').textContent = '賣出' + (band && x.bid ? ' ' + fmt(x.bid) : '');
    $('#roTag').textContent = cfg.readonly ? '唯讀模式' : '可下單'; $('#roTag').className = 'tag ' + (cfg.readonly ? 'ro' : 'rw');
    $('#roTag').title = cfg.readonly ? '到「下單紀錄」分頁關掉唯讀才能送單' : '';
    if (!tw && c) $('#buyBtn').title = '這個示範只接國內股票、期貨下單';
  }
  $('#ordPtype').onchange = function () { $('#ordPrice').classList.toggle('hidden', this.value !== 'LMT'); renderOrder(); };
  function askOrder(side) {
    var c = S.sel, x = q(c), pt = $('#ordPtype').value, price = '', fut = isFut(c);
    if (pt === 'BAND') { price = side === 'B' ? x.ask : x.bid; if (!price) { alert('現在沒有' + (side === 'B' ? '賣出' : '買進') + '價可以帶，請改用限價'); return; } pt = 'LMT'; price = String(price); }
    else if (pt === 'LMT') { price = $('#ordPrice').value.trim(); if (!price) { alert('請輸入限價'); return; } }
    S.ord = { code: c, side: side, ptype: pt, price: price, qty: parseInt($('#ordQty').value, 10), acc: +$('#ordAcc').value, confirmed: true };
    var demo = S.st.mode === 'demo', ro = S.st.order_cfg.readonly;
    $('#ordDlgTitle').innerHTML = '確認' + (side === 'B' ? '<span class="up">買進</span>' : '<span class="down">賣出</span>') + (demo ? '（模擬）' : '');
    $('#ordDlgBody').innerHTML = [['商品', c + ' ' + (x.name || '')], ['買賣', side === 'B' ? '買進' : '賣出'],
      ['價格', pt === 'MKT' ? '市價（' + (fut ? 'IOC' : '市價 IOC') + '）' : price + '（限價 ROD）'], ['數量', S.ord.qty + (fut ? ' 口' : ' 張')],
      ['帳號', $('#ordAcc').selectedOptions[0] ? $('#ordAcc').selectedOptions[0].textContent : ''], ['目前價', '買進 ' + fmt(x.bid) + '／賣出 ' + fmt(x.ask)],
      ['送到', demo ? '模擬（不會送到群益）' : ro ? '⚠ 唯讀模式：按了也不會送出' : '群益（真的會下單）']]
      .map(function (r) { return '<tr><td>' + r[0] + '</td><td><b>' + esc(r[1]) + '</b></td></tr>'; }).join('');
    $('#ordDlgErr').textContent = ''; $('#ordGo').disabled = false; $('#ordGo').textContent = '確認送出';
    $('#ordDlg').classList.remove('hidden');
  }
  $('#buyBtn').onclick = function () { askOrder('B'); };
  $('#sellBtn').onclick = function () { askOrder('S'); };
  $('#ordCancel').onclick = function () { $('#ordDlg').classList.add('hidden'); S.ord = null; };
  $('#ordGo').onclick = function () {
    if (!S.ord) return;
    $('#ordGo').disabled = true; $('#ordGo').textContent = '送出中…';
    post('/api/order', S.ord).then(function (j) {
      $('#ordDlgErr').innerHTML = '<span style="color:' + (j.ok ? '#22c993' : '#ff4d6a') + '">' + esc(j.msg) + '</span>';
      S.ord = null; setTimeout(function () { $('#ordDlg').classList.add('hidden'); }, j.ok ? 2500 : 6000);
    }).catch(function (er) { $('#ordDlgErr').textContent = er.message; S.ord = null; $('#ordGo').textContent = '已取消'; });
  };
  function fillOrderCfg(c) { $('#cfgRO').checked = c.readonly; $('#cfgMaxS').value = c.max_stock; $('#cfgMaxF').value = c.max_fut; }
  $('#cfgSave').onclick = function () {
    if (!$('#cfgRO').checked && S.st.mode !== 'demo' && !confirm('關掉唯讀後，確認視窗按「確認送出」就會真的送單到群益。確定？')) { $('#cfgRO').checked = true; return; }
    post('/api/order_cfg', { readonly: $('#cfgRO').checked, max_stock: +$('#cfgMaxS').value, max_fut: +$('#cfgMaxF').value })
      .then(function (j) { fillOrderCfg(j.order); $('#cfgMsg').textContent = '已儲存 ✓'; }).catch(function (er) { $('#cfgMsg').textContent = er.message; });
  };
  function renderOrders(st) {
    $('#ordTbl tbody').innerHTML = (st.orders || []).slice().reverse().map(function (o) {
      return '<tr><td>' + esc(o.at) + '</td><td>' + esc(o.mode) + '</td><td>' + esc(o.desc) + '</td><td>' + esc(o.acc || '') + '</td><td class="' + (o.ok ? 'down' : 'up') + '">' + esc(o.msg) + '</td></tr>';
    }).join('') || '<tr><td colspan="5" class="muted">還沒有委託</td></tr>';
  }

  /* ---------------- 國際盤、七巨頭 ---------------- */
  function renderIntl(st) {
    if (S.tab !== 'intl') return;
    $('#intlBox').innerHTML = st.intl.map(function (x) {
      return '<div class="icard" data-c="' + esc(x.code) + '"><div class="nm">' + esc(x.name) + '　<span class="tiny">' + esc(x.code) + '</span></div><div class="px ' + cls(x.chg) + '">' + fmt(x.last) +
        '</div><div class="' + cls(x.chg) + '">' + (x.chg == null ? '—' : (x.chg > 0 ? '▲' : x.chg < 0 ? '▼' : '') + fmt(Math.abs(x.chg)) + '　' + pct(x.pct)) + '</div><div class="tiny muted">' + esc(x.time || '尚無報價') + '</div></div>';
    }).join('');
    $('#usPhase').textContent = '美股現在：' + st.us_phase;
    $('#magTbl tbody').innerHTML = st.mag7.map(function (m) {
      var x = q(m.code), px = x.last || m.last || m.reg_last || m.pre_last;
      return '<tr data-c="' + esc(m.code) + '"><td><b>' + esc(m.code.replace('.US', '')) + '</b> <span class="muted">' + esc(String(m.name || '').slice(0, 6)) + '</span></td>' +
        '<td class="r ' + cls(m.reg_pct != null ? m.reg_pct : m.pre_pct) + '"><b>' + fmt(px, 2) + '</b></td>' +
        '<td class="r ' + cls(m.pre_pct) + '">' + pct(m.pre_pct) + '</td><td class="r ' + cls(m.reg_pct) + '">' + pct(m.reg_pct) + '</td></tr>';
    }).join('');
    $('#magNote').textContent = st.cfd.logged_in ? 'CFD 報價用買賣價中間價。盤前價是今天美東 04:00–09:30 最後一筆；儀表板沒開著的時段會從 1 分 K 回補。' : '美股 CFD 還沒登入：按右上「登入美股 CFD」。';
  }
  function gotoChart(c) { $$('#tabs button')[0].click(); selectCode(c); }
  $('#intlBox').onmousedown = function (e) { var d = e.target.closest('[data-c]'); if (d) gotoChart(d.getAttribute('data-c')); };
  $('#magTbl tbody').onmousedown = function (e) { var d = e.target.closest('[data-c]'); if (d) gotoChart(d.getAttribute('data-c')); };

  /* ---------------- 條件通知 ---------------- */
  var TYPES = [['price_up', '到價（漲到）'], ['price_down', '到價（跌到）'], ['pct_up', '漲幅 % 超過'], ['pct_down', '跌幅 % 超過'],
               ['volume', '爆量（5 日均量幾倍）'], ['new_high', '創 N 日新高'], ['ma_up', '站上 N 日均線'], ['ma_down', '跌破 N 日均線']];
  var NTYPE = { new_high: 1, ma_up: 1, ma_down: 1 };
  function soundOptions(sel) {
    var o = Object.keys(S.sounds).map(function (k) { return '<option value="' + k + '"' + (k === sel ? ' selected' : '') + '>' + S.sounds[k] + '</option>'; });
    S.files.forEach(function (f) { var k = 'file:' + f; o.push('<option value="' + esc(k) + '"' + (k === sel ? ' selected' : '') + '>🎵 ' + esc(f) + '</option>'); });
    return o.join('');
  }
  function dirty() { S.rulesDirty = true; $('#saveRules').textContent = '儲存（有變更）'; }
  function renderRules() {
    var tb = $('#ruleTbl tbody');
    tb.innerHTML = S.rules.map(function (a, i) {
      var typeSel = TYPES.map(function (t) { return '<option value="' + t[0] + '"' + (t[0] === a.type ? ' selected' : '') + '>' + t[1] + '</option>'; }).join('');
      var valIn = NTYPE[a.type]
        ? '<select class="val" data-f="value">' + [5, 10, 20, 60].map(function (n) { return '<option' + (n == a.value ? ' selected' : '') + '>' + n + '</option>'; }).join('') + '</select>'
        : '<input class="val" data-f="value" type="number" step="any" value="' + esc(a.value) + '">';
      return '<tr data-i="' + i + '"><td><input type="checkbox" data-f="on"' + (a.on ? ' checked' : '') + '></td>' +
        '<td><input class="code" data-f="code" value="' + esc(a.code) + '" maxlength="20"></td>' +
        '<td><select data-f="type">' + typeSel + '</select></td><td>' + valIn + '</td>' +
        '<td><select data-f="repeat"><option value="0"' + (a.repeat ? '' : ' selected') + '>只觸發一次</option><option value="1"' + (a.repeat ? ' selected' : '') + '>不限次</option></select></td>' +
        '<td><select data-f="sound">' + soundOptions(a.sound) + '</select></td>' +
        '<td><input type="checkbox" data-f="big"' + (a.big ? ' checked' : '') + '></td><td><input type="checkbox" data-f="tg"' + (a.tg ? ' checked' : '') + '></td>' +
        '<td><input type="checkbox" data-f="dc"' + (a.dc ? ' checked' : '') + '></td>' +
        '<td><button class="small ghost" data-act="try">試聽</button> <button class="small ghost" data-act="test">測試通知</button> <button class="small ghost danger" data-act="del">刪</button></td></tr>';
    }).join('');
    if (!S.rules.length) tb.innerHTML = '<tr><td colspan="10" class="muted">還沒有條件，按「＋ 新增條件」。</td></tr>';
  }
  $('#ruleTbl').addEventListener('input', function () { if (!S.rulesDirty) dirty(); });
  $('#ruleTbl').addEventListener('change', function (e) {
    var tr = e.target.closest('tr'), f = e.target.getAttribute('data-f'); if (!tr || !f) return;
    var a = S.rules[+tr.getAttribute('data-i')];
    a[f] = e.target.type === 'checkbox' ? e.target.checked : f === 'value' ? parseFloat(e.target.value) : f === 'repeat' ? e.target.value === '1' :
      f === 'code' ? e.target.value.trim().toUpperCase() : e.target.value;
    if (f === 'type') { if (NTYPE[a.type]) a.value = 20; renderRules(); }
    dirty();
  });
  $('#ruleTbl').addEventListener('click', function (e) {
    var act = e.target.getAttribute('data-act'); if (!act) return;
    var i = +e.target.closest('tr').getAttribute('data-i'), a = S.rules[i];
    if (act === 'try') play(a.sound, { label: '試聽', title: a.code, detail: '' });
    if (act === 'del') { S.rules.splice(i, 1); dirty(); renderRules(); }
    if (act === 'test') { if (S.rulesDirty) { alert('先按「儲存」再測試'); return; } post('/api/alert_test', { idx: i }).catch(function (er) { alert(er.message); }); }
  });
  $('#addRule').onclick = function () {
    var last = q(S.sel || '2330').last || 0;
    S.rules.push({ code: S.sel || '2330', type: 'price_up', value: last, sound: 'attention', big: true, tg: false, dc: false, on: true, repeat: false });
    dirty(); renderRules();
  };
  $('#saveRules').onclick = function () {
    post('/api/alerts', { alerts: S.rules }).then(function () { S.rulesDirty = false; S.rulesJson = ''; $('#saveRules').textContent = '已儲存 ✓'; setTimeout(function () { $('#saveRules').textContent = '儲存'; }, 1500); })
      .catch(function (er) { alert(er.message); });
  };
  $$('[data-push]').forEach(function (b) {
    b.onclick = function () { var p = b.getAttribute('data-push').split(':'); ac(); post('/api/demo_push', { code: p[0], kind: p[1] }); };
  });
  function renderAlertLog(list) {
    $('#alertLog').innerHTML = list.slice().reverse().map(function (ev) {
      var sent = Object.keys(ev.sent || {}).map(function (k) {
        var r = ev.sent[k], n = k === 'telegram' ? 'TG' : 'DC';
        return r === 'ok' ? n + ' ✓' : /還沒設定/.test(r) ? n + ' 未設定' : '<span title="' + esc(r) + '">' + n + ' ✗</span>';
      }).join('　');
      return '<li><span class="t">' + ev.ts + '</span><span class="lb">' + esc(ev.label) + '</span><b>' + esc(ev.title) + '</b>　' + esc(ev.detail) + (ev.test ? ' <span class="muted">（測試）</span>' : '') + (sent ? '<span class="sent">' + sent + '</span>' : '') + '</li>';
    }).join('') || '<li class="muted">還沒有通知</li>';
  }

  /* ---------------- 系統 LOG ---------------- */
  function loadLogs(reset) {
    if (reset) { S.logSince = 0; S.logRows = []; }
    var u = '/api/logs?since=' + S.logSince + '&q=' + encodeURIComponent($('#logQ').value) + '&level=' + $('#logLv').value;
    getJ(u).then(function (j) {
      S.logRows = S.logRows.concat(j.rows).slice(-800);
      if (j.rows.length) S.logSince = j.rows[j.rows.length - 1].id;
      $('#logTbl tbody').innerHTML = S.logRows.slice().reverse().map(function (r) {
        return '<tr class="' + r.lv + '"><td>' + r.t + '</td><td>' + r.lv + '</td><td>' + esc(r.src) + '</td><td>' + esc(r.msg) + '</td></tr>';
      }).join('') || '<tr><td colspan="4" class="muted">沒有符合的紀錄</td></tr>';
      $('#logInfo').textContent = '顯示 ' + S.logRows.length + ' 筆（新的在上面）';
    }).catch(function () {});
  }
  $('#logQ').oninput = function () { clearTimeout(S.logT); S.logT = setTimeout(function () { loadLogs(true); }, 300); };
  $('#logLv').onchange = function () { loadLogs(true); };

  /* ---------------- 通知設定 ---------------- */
  function renderNotifyState(n) {
    $('#tgState').textContent = n.telegram ? '已設定' : n.tg_token ? '缺 Chat ID' : '未設定'; $('#tgState').className = 'tag' + (n.telegram ? ' on' : '');
    $('#dcState').textContent = n.discord ? '已設定' : '未設定'; $('#dcState').className = 'tag' + (n.discord ? ' on' : '');
  }
  function setMsg(t) { $('#setMsg').textContent = t; }
  $('#setBtn').onclick = function () {
    $('#setDlg').classList.remove('hidden'); setMsg(''); fillPref();
    $('#soundTry').innerHTML = Object.keys(S.sounds).filter(function (k) { return k !== 'none'; }).map(function (k) { return '<button class="small ghost" data-s="' + k + '">▶ ' + S.sounds[k] + '</button>'; }).join('') +
      S.files.map(function (f) { return '<button class="small ghost" data-s="file:' + esc(f) + '">▶ ' + esc(f) + '</button>'; }).join('');
  };
  $('#soundTry').onclick = function (e) { var k = e.target.getAttribute('data-s'); if (k) play(k, { label: '試聽', title: '台積電', detail: '成交量超過 5 日均量 2 倍' }); };
  $('#setClose').onclick = function () { $('#setDlg').classList.add('hidden'); };
  $('#setSave').onclick = function () {
    post('/api/notify', { tg_token: $('#tgToken').value, tg_chat: $('#tgChat').value, dc_webhook: $('#dcHook').value })
      .then(function (j) { $('#tgToken').value = ''; $('#tgChat').value = ''; $('#dcHook').value = ''; renderNotifyState(j.notify); setMsg('已存好 ✓'); })
      .catch(function (er) { setMsg(er.message); });
  };
  $('#tgFind').onclick = function () {
    var p = $('#tgToken').value ? post('/api/notify', { tg_token: $('#tgToken').value }) : Promise.resolve();
    p.then(function () { return post('/api/tg_chatid'); }).then(function (j) { $('#tgToken').value = ''; renderNotifyState(j.notify); setMsg(j.msg); })
      .catch(function (er) { setMsg(er.message); });
  };
  function testCh(ch) { setMsg('傳送中…'); post('/api/notify_test', { channel: ch }).then(function (j) { setMsg(j.msg); }).catch(function (er) { setMsg(er.message); }); }
  $('#tgTest').onclick = function () { testCh('telegram'); };
  $('#dcTest').onclick = function () { testCh('discord'); };
  $('#tgClear').onclick = function () { if (confirm('斷開 Telegram？\n會刪掉這台電腦存的 Bot Token 和 Chat ID，之後不會再傳到 Telegram。')) post('/api/notify', { clear_tg_token: 1, clear_tg_chat: 1 }).then(function (j) { renderNotifyState(j.notify); setMsg('已斷開 Telegram'); }); };
  $('#dcClear').onclick = function () { if (confirm('斷開 Discord？\n會刪掉這台電腦存的 Webhook，之後不會再傳到 Discord。')) post('/api/notify', { clear_dc_webhook: 1 }).then(function (j) { renderNotifyState(j.notify); setMsg('已斷開 Discord'); }); };
  function fillPref() {
    $('#bigSize').value = String(PREF.bigSize); $('#bigSec').value = String(PREF.bigSec);
    $('#vol').value = Math.round(PREF.vol * 100); $('#volTxt').textContent = Math.round(PREF.vol * 100) + '%'; $('#volRep').value = String(PREF.rep);
  }
  $('#bigSize').onchange = function () { PREF.bigSize = +this.value; savePref(); };
  $('#bigSec').onchange = function () { PREF.bigSec = +this.value; savePref(); };
  $('#vol').oninput = function () { PREF.vol = this.value / 100; $('#volTxt').textContent = this.value + '%'; savePref(); if (MG) MG.gain.value = PREF.vol; };
  $('#vol').onchange = function () { play1('dingdong'); };
  $('#volRep').onchange = function () { PREF.rep = +this.value; savePref(); };
  $('#bigPreview').onclick = function () {
    $('#setDlg').classList.add('hidden');
    showBig({ label: '到價（漲到）', title: (S.sel || '2330') + ' ' + (q(S.sel || '2330').name || ''), detail: '成交 ' + fmt(q(S.sel || '2330').last) + '（預覽）', ts: new Date().toLocaleTimeString('zh-TW', { hour12: false }), code: S.sel || '2330', test: true });
    play('attention', { title: '預覽' });
  };

  /* ---------------- 技術分析：繪圖、圖上設警示、進出場標記、截圖 ---------------- */
  var DR = { tool: null, a: null, hover: null, mk: null, mkSeries: null, trades: { rows: [], files: [], products: {} }, mkProd: 'auto' };
  function curChart() { return S.view === 'intra' ? CI : CK; }
  function curSeries() { return S.view === 'intra' ? SI.p : SK.k; }
  function drawKey() { return 'draw:' + S.sel + '|' + (S.view === 'intra' ? 'intra' : S.res); }
  function drawings() { try { return JSON.parse(localStorage.getItem(drawKey()) || '[]'); } catch (e) { return []; } }
  function setDrawings(a) { localStorage.setItem(drawKey(), JSON.stringify(a)); }
  function tKey(t) { return typeof t === 'object' && t ? t.year + '-' + ('0' + t.month).slice(-2) + '-' + ('0' + t.day).slice(-2) : t; }
  function cvXY(e) { var r = $('#drawCv').getBoundingClientRect(); return { x: e.clientX - r.left, y: e.clientY - r.top }; }
  function ptAt(xy) {
    var ch = curChart(), sr = curSeries(); if (!ch) return null;
    var t = ch.timeScale().coordinateToTime(xy.x), p = sr.coordinateToPrice(xy.y);
    if (t == null && S.lastTimes && S.lastTimes.length) t = S.lastTimes[S.lastTimes.length - 1];
    return p == null ? null : { time: tKey(t), price: +p.toPrecision(7) };
  }
  function toXY(pt) {
    var ch = curChart(), sr = curSeries(); if (!ch || !pt) return null;
    var x = ch.timeScale().timeToCoordinate(pt.time), y = sr.priceToCoordinate(pt.price);
    return x == null || y == null ? null : { x: x, y: y };
  }
  function redraw() {
    var cv = $('#drawCv'); if (!cv || !S.sel) return;
    var dpr = window.devicePixelRatio || 1, w = cv.clientWidth, h = cv.clientHeight;
    if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) { cv.width = Math.round(w * dpr); cv.height = Math.round(h * dpr); }
    var g = cv.getContext('2d'); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, w, h);
    var list = drawings();
    if (DR.tool === 'trend' && DR.a && DR.hover) list = list.concat([{ t: 'trend', a: DR.a, b: DR.hover, ghost: 1 }]);
    list.forEach(function (d) {
      if (d.t === 'trend') {
        var p1 = toXY(d.a), p2 = toXY(d.b); if (!p1 || !p2) return;
        g.strokeStyle = d.ghost ? 'rgba(245,197,66,.5)' : '#f5c542'; g.lineWidth = 2; g.beginPath(); g.moveTo(p1.x, p1.y); g.lineTo(p2.x, p2.y); g.stroke();
        [p1, p2].forEach(function (p) { g.fillStyle = '#f5c542'; g.beginPath(); g.arc(p.x, p.y, 3, 0, 7); g.fill(); });
      } else if (d.t === 'text') {
        var p = toXY(d); if (!p) return;
        g.font = 'bold 15px "Microsoft JhengHei"'; var tw = g.measureText(d.text).width;
        g.fillStyle = 'rgba(14,17,23,.75)'; g.fillRect(p.x - 3, p.y - 17, tw + 8, 22);
        g.fillStyle = '#ffd35c'; g.fillText(d.text, p.x + 1, p.y);
      }
    });
  }
  function hlines(series) {     // 水平線＋警示線（跟成本／停損停利線一起用 addPL 管理）
    drawings().forEach(function (d) { if (d.t === 'h') addPL(series, d.price, '#f5c542', '', 0); });
    (S.st ? S.st.alerts : []).forEach(function (a) {
      if (a.code === S.sel && a.on && (a.type === 'price_up' || a.type === 'price_down'))
        addPL(series, a.value, '#ff9f1a', '🔔 ' + (a.type === 'price_up' ? '漲到' : '跌到'), 1);
    });
  }
  function afterChart(series, times) {
    S.lastTimes = times; hlines(series); setMarks(series, times); redraw();
  }
  function setTool(t) {
    DR.tool = DR.tool === t ? null : t; DR.a = null; DR.hover = null;
    $$('#drawBar [data-tool]').forEach(function (b) { b.classList.toggle('on', b.getAttribute('data-tool') === DR.tool); });
    $('#chartWrap').classList.toggle('drawing', !!DR.tool);
    $('#drawHint').textContent = { alert: '在圖上點你要的價位', hline: '點一下放水平線', trend: '點起點，再點終點', text: '點一下放文字' }[DR.tool] || '';
    redraw();
  }
  $('#drawBar').onclick = function (e) {
    var b = e.target.closest('button'); if (!b) return;
    var t = b.getAttribute('data-tool'), act = b.getAttribute('data-act');
    if (t) { if (t === 'alert' && e.shiftKey) { openQuickAlert(q(S.sel).last); return; } setTool(t); return; }
    if (act === 'undo') { var a = drawings(); a.pop(); setDrawings(a); loadChart(false); }
    if (act === 'clear' && confirm('清除這張圖（' + S.sel + '）的所有繪圖？')) { setDrawings([]); loadChart(false); }
    if (act === 'shot') screenshot();
    if (act === 'marks') openMarks();
  };
  $('#drawCv').addEventListener('mousemove', function (e) { if (DR.tool === 'trend' && DR.a) { DR.hover = ptAt(cvXY(e)); redraw(); } });
  $('#drawCv').addEventListener('click', function (e) {
    var pt = ptAt(cvXY(e)); if (!pt) return;
    var a = drawings();
    if (DR.tool === 'alert') { setTool(null); openQuickAlert(pt.price); return; }
    if (DR.tool === 'hline') { a.push({ t: 'h', price: pt.price }); setDrawings(a); setTool(null); loadChart(false); return; }
    if (DR.tool === 'text') {
      var tx = prompt('要標注的文字：'); setTool(null); if (!tx) return;
      a.push({ t: 'text', time: pt.time, price: pt.price, text: tx.slice(0, 40) }); setDrawings(a); redraw(); return;
    }
    if (DR.tool === 'trend') {
      if (!DR.a) { DR.a = pt; return; }
      a.push({ t: 'trend', a: DR.a, b: pt }); setDrawings(a); setTool(null);
    }
  });
  window.addEventListener('keydown', function (e) { if (e.key === 'Escape' && DR.tool) setTool(null); });
  setInterval(redraw, 400);      // 拖曳、縮放、價格軸自動調整後重畫

  /* 圖上設警示 */
  function tickRound(c, p) {        // 對齊跳動單位：股票依價位、台指 1 點、其他取 2 位小數
    var t = 0.01;
    if (isFut(c)) t = /^(TX|MTX|TMF)/.test(c) ? 1 : p >= 500 ? 5 : p >= 100 ? 1 : 0.5;
    else if (kindOf(c) === 'tw' && /^\d/.test(c)) t = p < 10 ? .01 : p < 50 ? .05 : p < 100 ? .1 : p < 500 ? .5 : p < 1000 ? 1 : 5;
    else if (kindOf(c) === 'os') t = 0.25;
    return +(Math.round(p / t) * t).toFixed(2);
  }
  function openQuickAlert(price) {
    if (!S.sel) return;
    var last = q(S.sel).last;
    $('#qaCode').textContent = S.sel + ' ' + (q(S.sel).name || '');
    $('#qaNow').textContent = '現價 ' + fmt(last) + (price ? '　你點的價位 ' + fmt(price) : '');
    $('#qaType').value = price && last && price < last ? 'price_down' : 'price_up';
    $('#qaVal').value = price ? tickRound(S.sel, +price) : '';
    $('#qaSound').innerHTML = soundOptions('attention'); $('#qaErr').textContent = '';
    qaType(); $('#qaDlg').classList.remove('hidden');
  }
  function qaType() {
    var t = $('#qaType').value, n = NTYPE[t];
    $('#qaNL').classList.toggle('hidden', !n); $('#qaValL').classList.toggle('hidden', !!n);
    $('#qaValL').firstChild.textContent = { price_up: '價格', price_down: '價格', volume: '幾倍', pct_up: '漲幅 %', pct_down: '跌幅 %' }[t] || '數值';
    if (t === 'volume' && !(+$('#qaVal').value < 20)) $('#qaVal').value = 2;
    if ((t === 'pct_up' || t === 'pct_down') && !(+$('#qaVal').value < 11)) $('#qaVal').value = 3;
  }
  $('#qaType').onchange = qaType;
  $('#qaCancel').onclick = function () { $('#qaDlg').classList.add('hidden'); };
  $('#qaSave').onclick = function () {
    var t = $('#qaType').value, v = NTYPE[t] ? +$('#qaN').value : parseFloat($('#qaVal').value);
    if (!(v > 0)) { $('#qaErr').textContent = '請填數字'; return; }
    var rule = { code: S.sel, type: t, value: v, sound: $('#qaSound').value, big: $('#qaBig').checked, tg: $('#qaTg').checked,
                 dc: $('#qaDc').checked, on: true, repeat: $('#qaRep').value === '1' };
    post('/api/alerts', { alerts: S.rules.concat([rule]) }).then(function () {
      S.rulesDirty = false; S.rulesJson = ''; $('#qaDlg').classList.add('hidden');
      $('#drawHint').textContent = '已設警示：' + S.sel + ' ' + $('#qaType').selectedOptions[0].textContent + ' ' + v + '（在「條件通知」分頁可以改）';
      setTimeout(loadChart.bind(null, false), 1200);
    }).catch(function (er) { $('#qaErr').textContent = er.message; });
  };

  /* 進出場標記 */
  function tsOf(s) { var m = s.match(/(\d+)-(\d+)-(\d+) (\d+):(\d+):(\d+)/); return Date.UTC(+m[1], m[2] - 1, +m[3], +m[4], +m[5], +m[6]) / 1000; }
  function codeWords(c) {
    var x = q(c), w = [c, c.replace(/\.US$/, '').replace(/^\w+,/, '').replace(/0000$/, '')];
    if (x.name) w.push(x.name.replace(/近$|\d+$/, ''));
    var root = isFut(c) ? c.replace(/\d+$/, '') : null;
    if (root) w = w.concat({ TX: ['FITX', '臺股期貨', '台指', 'TXF'], MTX: ['FIMTX', '小型臺指', '小台', 'MXF'], TMF: ['FITM', '微型臺指', '微台'] }[root] || [root]);
    return w.filter(Boolean);
  }
  function markRows() {
    var rows = DR.trades.rows || [];
    if (DR.mkProd !== 'auto') return rows.filter(function (r) { return r.pcode === DR.mkProd; });
    var w = codeWords(S.sel || '');
    return rows.filter(function (r) { return w.some(function (k) { return k && (r.pcode === k || String(r.product).indexOf(k) >= 0 || (k.length >= 2 && String(r.pcode).indexOf(k) === 0)); }); });
  }
  function marksDays() {
    if (!$('#mkShow').checked) return 3;
    var rows = markRows(); if (!rows.length) return 3;
    return Math.max(3, Math.min(30, Math.ceil((Date.now() - new Date(rows[0].dt.replace(' ', 'T')).getTime()) / 864e5) + 1));
  }
  function nearest(times, t) {
    var lo = 0, hi = times.length - 1; if (hi < 0) return null;
    while (lo < hi) { var mid = (lo + hi) >> 1; if (times[mid] < t) lo = mid + 1; else hi = mid; }
    if (lo > 0 && times[lo] > t) lo--;                     // 落在這根 K 棒裡
    return times[lo];
  }
  function setMarks(series, times) {
    var list = [];
    if ($('#mkShow').checked && times && times.length) {
      var daily = typeof times[0] === 'string', span = daily ? 0 : (S.view === 'intra' ? 60 : S.res === '5' ? 300 : 60);
      markRows().forEach(function (r) {
        var t;
        if (daily) { t = nearest(times, r.day); if (!t || r.day < times[0]) return; }
        else {
          var ts = tsOf(r.dt); if (ts < times[0] - span || ts > times[times.length - 1] + 86400) return;
          t = nearest(times, ts);
        }
        var B = r.side === 'B';
        list.push({ time: t, position: B ? 'belowBar' : 'aboveBar', shape: B ? 'arrowUp' : 'arrowDown', color: B ? '#ff4d6a' : '#22c993',
                    text: $('#mkText').checked ? (r.tag !== '成交' ? r.tag : '') + (B ? '買' : '賣') + (r.qty > 1 ? r.qty : '') + ' ' + fmt(r.price) : '' });
      });
      list.sort(function (a, b) { return a.time < b.time ? -1 : a.time > b.time ? 1 : 0; });
    }
    try {
      if (DR.mk && DR.mkSeries !== series) { DR.mk.setMarkers([]); DR.mk = null; }
      if (!DR.mk) { DR.mk = LC.createSeriesMarkers(series, []); DR.mkSeries = series; }
      DR.mk.setMarkers(list);
    } catch (e) { console.warn(e); }
    $('#marksBtn').textContent = '📍 進出場標記' + (list.length ? '（' + list.length + '）' : '');
  }
  function fillMk(j) {
    DR.trades = j;
    var p = Object.keys(j.products || {});
    $('#mkProd').innerHTML = '<option value="auto">自動（跟目前圖表）</option>' + p.map(function (k) {
      return '<option value="' + esc(k) + '"' + (k === DR.mkProd ? ' selected' : '') + '>' + esc(k) + '（' + j.products[k] + ' 筆）</option>'; }).join('');
    $('#mkProd').value = p.indexOf(DR.mkProd) >= 0 ? DR.mkProd : 'auto';
    $('#mkInfo').innerHTML = (j.rows || []).length ? '目前有 <b>' + j.rows.length + '</b> 筆成交（' + esc(j.rows[0].dt.slice(0, 10)) + ' ～ ' + esc(j.rows[j.rows.length - 1].dt.slice(0, 10)) +
      '）　來源：' + esc((j.files || []).join('、')) + '<br>目前圖表 ' + esc(S.sel || '') + ' 對到 <b>' + markRows().length + '</b> 筆' : '<span class="muted">還沒有資料</span>';
  }
  function openMarks() { $('#mkMsg').textContent = ''; getJ('/api/trades').then(fillMk); $('#mkDlg').classList.remove('hidden'); }
  $('#mkClose').onclick = function () { $('#mkDlg').classList.add('hidden'); loadChart(true); };
  $('#mkProd').onchange = function () { DR.mkProd = this.value; fillMk(DR.trades); };
  $('#mkShow').onchange = $('#mkText').onchange = function () { loadChart(false); };
  $('#mkFetch').onclick = function () {
    var b = this; b.disabled = true; $('#mkMsg').innerHTML = '<span class="muted">向群益查詢中…（群益規定每次查詢隔 5 秒，約 1 分鐘）</span>';
    post('/api/trades_fetch').then(function (j) { fillMk(j); $('#mkMsg').innerHTML = '<span style="color:#22c993">' + esc(j.msg) + '</span>'; })
      .catch(function (er) { $('#mkMsg').textContent = er.message; }).then(function () { b.disabled = false; });
  };
  $('#mkFile').onchange = function () {
    var files = Array.prototype.slice.call(this.files); this.value = '';
    files.reduce(function (p, f) {
      return p.then(function () {
        return new Promise(function (ok, bad) {
          if (f.size > 8e6) { bad(new Error(f.name + ' 太大（8MB 以內）')); return; }
          var rd = new FileReader();
          rd.onload = function () { post('/api/trades_upload', { name: f.name, data: String(rd.result).split(',')[1] }).then(function (j) { fillMk(j); $('#mkMsg').innerHTML = '<span style="color:#22c993">' + esc(j.msg) + '</span>'; ok(); }).catch(bad); };
          rd.onerror = function () { bad(new Error('讀不到 ' + f.name)); }; rd.readAsDataURL(f);
        });
      });
    }, Promise.resolve()).catch(function (er) { $('#mkMsg').textContent = er.message; });
  };
  $('#mkClear').onclick = function () { if (confirm('清除所有已上傳／抓到的成交資料？（不會動到群益的資料）')) post('/api/trades_clear').then(fillMk); };
  getJ('/api/trades').then(function (j) { DR.trades = j; }).catch(function () {});

  /* 一鍵截圖：K 線＋繪圖＋標記，存 PNG，也複製到剪貼簿 */
  function screenshot() {
    var ch = curChart(); if (!ch) return;
    var shot = ch.takeScreenshot(), dc = $('#drawCv'), H = 44, F = 26;
    var out = document.createElement('canvas'); out.width = shot.width; out.height = shot.height + H + F;
    var g = out.getContext('2d'), k = shot.width / (dc.clientWidth || shot.width);
    g.fillStyle = '#0e1117'; g.fillRect(0, 0, out.width, out.height);
    g.drawImage(shot, 0, H);
    g.drawImage(dc, 0, H, dc.clientWidth * k, dc.clientHeight * k);
    g.fillStyle = '#e6e9ef'; g.font = 'bold ' + Math.round(20 * k) + 'px "Microsoft JhengHei"';
    var x = q(S.sel);
    g.fillText($('#chartTitle').textContent + '　' + fmt(x.last) + '　' + pct(x.pct), 12, H * 0.68);
    g.fillStyle = '#8a93a6'; g.font = Math.round(12 * k) + 'px "Microsoft JhengHei"';
    g.fillText('資料來源：群益期貨 API　' + new Date().toLocaleString('zh-TW', { hour12: false }) + '　僅供教學示範，不構成投資建議', 12, out.height - 8);
    var d0 = new Date(), p2 = function (n) { return ('0' + n).slice(-2); };
    var name = 'chart_' + String(S.sel).replace(/[^\w]/g, '_') + '_' + d0.getFullYear() + p2(d0.getMonth() + 1) + p2(d0.getDate()) + '_' + p2(d0.getHours()) + p2(d0.getMinutes()) + p2(d0.getSeconds()) + '.png';
    out.toBlob(function (blob) {
      var a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = name; a.click();
      var msg = '已存成 ' + name + '（在「下載」資料夾）';
      if (navigator.clipboard && window.ClipboardItem) {
        navigator.clipboard.write([new ClipboardItem({ 'image/png': blob })]).then(function () { $('#drawHint').textContent = msg + '，也已複製，可以直接貼到 LINE'; })
          .catch(function () { $('#drawHint').textContent = msg; });
      } else $('#drawHint').textContent = msg;
    });
  }

  /* ---------------- 計時器 ---------------- */
  setInterval(loadTicks, 1000);
  setInterval(loadIndex, 5000);
  setInterval(function () { loadNews(true); }, 180000);
  setInterval(function () { if (S.tab === 'log' && $('#logAuto').checked) loadLogs(false); }, 2000);
  setTimeout(loadIndex, 1500);
  getJ('/api/sounds').then(function (j) { S.files = j.files || []; });
  if (window.speechSynthesis) speechSynthesis.getVoices();
  poll();
})();
