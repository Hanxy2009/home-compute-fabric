/* 总控台前端逻辑（移动端优先 · 无框架 · 原生 JS + ECharts） */
(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  function bindActivate(el, fn) {
    el.addEventListener('click', fn);
    el.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); fn(); } });
  }

  const ICONS = { wu: '🖥', msi: '🎮', phone: '📱', pi: '🍓', onecloud: '☁️', bhouse: '🏠', pad8: '📟' };
  const METRICS = [
    { key: 'cpu', label: 'CPU', unit: '%', color: '#3B82F6' },
    { key: 'mem_pct', label: '内存', unit: '%', color: '#10B981' },
    { key: 'temp', label: '温度', unit: '°C', color: '#F59E0B' },
    { key: 'gpu', label: 'GPU', unit: '%', color: '#A855F7' },
    { key: 'gpu_temp', label: 'GPU温度', unit: '°C', color: '#EF4444' },
  ];
  const WINDOWS = [{ k: '1h', l: '1h' }, { k: '24h', l: '24h' }, { k: '7d', l: '7d' }];
  const STATUS_LABEL = { queued: '排队中', running: '运行中', done: '已完成', failed: '失败', cancelled: '已取消' };

  const S = {
    token: localStorage.getItem('zk_token') || '',
    state: null,
    tab: 'home',
    curDevice: null,
    deviceFromTab: 'home',
    deviceScrollY: 0,
    powerCap: null,
    powerMin: '30',
    powerDirty: false,
    powerDragging: false,
    perfLive: null,
    perfLiveTs: 0,
    lastAction: null,
    monSeq: 0,
    netFails: 0,
    taskKey: null,
    connBad: false,
    mon: { device: 'wu', metrics: ['cpu', 'mem_pct'], window: '1h' },
    chart: null,
    sheet: null,
    pollTimer: null,
    holdTimer: null,
    holdRAF: null,
  };

  // ---------------- API ----------------
  async function api(path, opts) {
    opts = opts || {};
    const headers = Object.assign({ 'Content-Type': 'application/json' }, opts.headers || {});
    if (S.token) headers['Authorization'] = 'Bearer ' + S.token;
    const res = await fetch(path, { method: opts.method || 'GET', headers, body: opts.body ? JSON.stringify(opts.body) : undefined });
    if (res.status === 401) { showLogin('令牌无效或已过期，请重新输入'); throw new Error('unauthorized'); }
    if (res.status === 204) return null;
    let data = null;
    try { data = await res.json(); } catch (e) { data = null; }
    if (!res.ok) throw new Error((data && (data.detail || data.message)) || ('HTTP ' + res.status));
    return data;
  }

  function showLogin(err) {
    $('app').classList.add('hidden');
    $('login').classList.remove('hidden');
    $('loginErr').textContent = err || '';
    if (S.pollTimer) { clearInterval(S.pollTimer); S.pollTimer = null; }
  }

  function showApp() {
    $('login').classList.add('hidden');
    $('app').classList.remove('hidden');
  }

  function toast(msg, isErr) {
    const t = $('toast');
    t.textContent = msg;
    t.className = 'toast' + (isErr ? ' err' : '');
    t.classList.remove('hidden');
    clearTimeout(t._timer);
    t._timer = setTimeout(() => t.classList.add('hidden'), isErr ? 4200 : 2600);
  }

  function timeAgo(ts) {
    if (!ts) return '—';
    const d = Math.max(0, Math.floor(Date.now() / 1000) - ts);
    if (d < 60) return d + ' 秒前';
    if (d < 3600) return Math.floor(d / 60) + ' 分钟前';
    if (d < 86400) return Math.floor(d / 3600) + ' 小时前';
    return Math.floor(d / 86400) + ' 天前';
  }

  function fmt(v, unit, digits) {
    if (v === null || v === undefined || isNaN(v)) return '—';
    const n = Number(v);
    return (digits === undefined ? (Math.abs(n) >= 100 ? 0 : 1) : digits) === 0 ? Math.round(n) + (unit || '') : n.toFixed(digits === undefined ? 1 : digits) + (unit || '');
  }

  // ---------------- state fetch & render ----------------
  async function fetchState(silent) {
    try {
      const st = await api('/api/v1/state');
      S.state = st;
      S.netFails = 0;
      if (S.connBad) S.connBad = false; // 恢复后 renderAll 写回在线数
      renderAll();
      return true;
    } catch (e) {
      if (e.message === 'unauthorized') return false;
      S.netFails += 1;
      if (S.netFails >= 2) S.connBad = true; // 滞回：连续 2 次失败才标记，防 5s 抖动
      if (S.connBad) {
        const c = $('onlineChip');
        if (c) { c.textContent = '连接中断'; c.className = 'chip bad'; }
      }
      if (!silent) toast('状态获取失败: ' + e.message, true);
      return false;
    }
  }

  function renderAll() {
    if (!S.state) return;
    const st = S.state;
    $('onlineChip').textContent = (st.summary ? st.summary.online : '?') + '/' + (st.summary ? st.summary.total : '?') + ' 在线';
    renderHome();
    renderDevices();
    renderMonitorChips();
    const _ae = document.activeElement;
    const _inPower = _ae && _ae.closest && _ae.closest('#powerCard');
    if (S.tab === 'device' && S.curDevice && !S.powerDragging && !_inPower) renderDeviceDetail();
  }

  function metricLine(m) {
    if (!m) return '<span class="muted">暂无指标</span>';
    const parts = [];
    if (m.cpu !== null && m.cpu !== undefined) parts.push('<span class="mv">CPU <b>' + fmt(m.cpu, '%', 0) + '</b></span>');
    if (m.mem_pct !== null && m.mem_pct !== undefined) parts.push('<span class="mv">内存 <b>' + fmt(m.mem_pct, '%', 0) + '</b></span>');
    if (m.temp !== null && m.temp !== undefined) parts.push('<span class="mv">温度 <b>' + fmt(m.temp, '°C', 1) + '</b></span>');
    if (m.gpu !== null && m.gpu !== undefined) parts.push('<span class="mv">GPU <b>' + fmt(m.gpu, '%', 0) + '</b></span>');
    if (m.gpu_temp !== null && m.gpu_temp !== undefined) parts.push('<span class="mv">GPU温度 <b>' + fmt(m.gpu_temp, '°C', 0) + '</b></span>');
    if (!parts.length) {
      const ex = m.extra || {};
      if (ex.gateway_ok) return '<span class="muted">HTTP 正常（无SSH指标）</span>';
      if (ex.source === 'tailnet') return '<span class="muted">tailnet 在线（待凭据）</span>';
      if (ex.note) return '<span class="muted">' + esc(String(ex.note).slice(0, 24)) + '</span>';
      return '<span class="muted">暂无指标</span>';
    }
    return parts.join('');
  }

  function renderHome() {
    const st = S.state;
    const sum = st.summary || {};
    const cloud = st.cloud || {};
    const chips = [
      '<span class="chip">在线 ' + (sum.online || 0) + '/' + (sum.total || 0) + '</span>',
      '<span class="chip">均 CPU ' + (sum.avg_cpu != null ? fmt(sum.avg_cpu, '%', 0) : '—') + '</span>',
      '<span class="chip">均内存 ' + (sum.avg_mem != null ? fmt(sum.avg_mem, '%', 0) : '—') + '</span>',
      '<span class="chip ' + (cloud.ok ? 'ok' : 'bad') + '">云同步 ' + (cloud.ok ? '正常' : '异常') + '</span>',
      '<span class="chip ' + (st.policy && st.policy.wol && st.policy.wol.allowed ? 'ok' : 'warn') + '">WOL ' + (st.policy && st.policy.wol && st.policy.wol.allowed ? '允许' : '禁开窗口') + '</span>',
    ];
    $('summaryChips').innerHTML = chips.join('');
    const alerts = st.alerts || [];
    const ab = $('alertBand');
    if (alerts.length) {
      ab.innerHTML = alerts.map((a) => '<div class="alert-item ' + esc(a.level) + '">⚠ ' + esc(a.text) + '</div>').join('');
      ab.classList.remove('hidden');
    } else ab.classList.add('hidden');

    $('homeDeviceHint').textContent = '点击卡片查看详情与控制';
    $('deviceGrid').innerHTML = (st.devices || []).map((d) => {
      const m = d.metrics;
      return '<div class="device-card ' + (d.online ? 'online' : 'offline') + '" data-device="' + esc(d.id) + '" role="button" tabindex="0">' +
        '<div class="dev-top"><span class="dev-icon">' + (ICONS[d.icon] || '◈') + '</span><span class="dev-badge ' + (d.online ? 'ok' : 'off') + '">' + (d.online ? '在线' : '离线') + '</span></div>' +
        '<div class="dev-name">' + esc(d.name) + '</div>' +
        '<div class="dev-sub">' + esc(d.subtitle) + '</div>' +
        '<div class="dev-metrics">' + metricLine(m) + '</div>' +
        '<div class="dev-foot">' + (d.online ? ('更新 ' + timeAgo(d.last_seen)) : '待接入/离线') + '<span class="arrow">›</span></div>' +
        '</div>';
    }).join('');

    $('consoleGrid').innerHTML = (st.consoles || []).map((c) =>
      '<a class="console-card" href="' + esc(c.url) + '" target="_blank" rel="noopener">' +
      '<div class="c-top"><span class="dot ' + (c.ok ? 'ok' : 'bad') + '"></span><span class="c-name">' + esc(c.name) + '</span><span class="c-open">打开 ›</span></div>' +
      '<div class="c-desc">' + esc(c.desc || '') + '</div><div class="c-detail">' + esc(c.detail || '') + '</div></a>'
    ).join('');

    const wol = (st.policy && st.policy.wol) || {};
    $('quickActions').innerHTML =
      '<button class="quick-btn" data-quick="wol"' + (wol.allowed ? '' : ' disabled') + ' title="' + esc(wol.reason || '') + '">⏻ WOL 唤醒 MSI</button>' +
      '<button class="quick-btn" data-quick="task">⚡ 提交算力任务</button>' +
      '<button class="quick-btn" data-quick="sync">☁ 立即云同步</button>' +
      '<button class="quick-btn" data-quick="collect">↻ 立即采集 WU</button>';

    document.querySelectorAll('#deviceGrid .device-card').forEach((el) => bindActivate(el, () => openDevice(el.dataset.device)));
    const qa = $('quickActions');
    qa.querySelectorAll('[data-quick]').forEach((el) => el.addEventListener('click', () => {
      const q = el.dataset.quick;
      if (q === 'task') { switchTab('tasks'); }
      else if (q === 'sync') { runActionDirect('wu.cloud_sync_now'); }
      else if (q === 'collect') { runActionDirect('wu.collect_now'); }
      else if (q === 'wol') openActionSheet('msi.wol');
    }));
  }

  function renderDevices() {
    const st = S.state;
    $('deviceList').innerHTML = (st.devices || []).map((d) =>
      '<div class="device-row" data-device="' + esc(d.id) + '" role="button" tabindex="0">' +
      '<span class="dev-icon">' + (ICONS[d.icon] || '◈') + '</span>' +
      '<div class="grow"><div class="row-title">' + esc(d.name) + ' <span class="dev-badge ' + (d.online ? 'ok' : 'off') + '">' + (d.online ? '在线' : '离线') + '</span></div>' +
      '<div class="dev-sub">' + esc(d.subtitle) + '</div>' +
      '<div class="dev-metrics">' + metricLine(d.metrics) + '</div></div><span class="arrow">›</span></div>'
    ).join('');
    document.querySelectorAll('#deviceList .device-row').forEach((el) => bindActivate(el, () => openDevice(el.dataset.device)));
  }

  // ---------------- device detail ----------------
  function openDevice(id, opts) {
    opts = opts || {};
    if (!opts.fromPop) {
      S.deviceFromTab = (S.tab && S.tab !== 'device') ? S.tab : (S.deviceFromTab || 'home');
      S.deviceScrollY = window.scrollY;
      try { history.pushState({ zk: 1, view: 'device', id: id }, '', '#device'); } catch (e) {}
    }
    S.curDevice = id;
    S.tab = 'device';
    document.querySelectorAll('.tab').forEach((t) => t.classList.remove('active'));
    switchView('view-device');
    renderDeviceDetail();
  }

  function leaveDeviceFromHistory() {
    hideSheetOnly();
    S.curDevice = null;
    const from = S.deviceFromTab || 'devices';
    const y = S.deviceScrollY || 0;
    switchTab(from, { fromPop: true, keepScroll: true });
    const restore = () => { try { window.scrollTo(0, y); } catch (e) {} };
    setTimeout(() => { requestAnimationFrame(() => { restore(); setTimeout(restore, 50); }); }, 0);
  }

  function currentDevice() {
    if (!S.state) return null;
    return (S.state.devices || []).find((d) => d.id === S.curDevice) || null;
  }

  function powerCardHtml(d, ex) {
    const live = (S.perfLive && (Date.now() - S.perfLiveTs) < 15000) ? S.perfLive : null;
    const perf = live || (ex && ex.perf) || {};
    const ac = perf.ac != null ? perf.ac : null;
    const dc = perf.dc != null ? perf.dc : null;
    if (S.powerCap === null) {
      const init = ac != null ? ac : 100;
      S.powerCap = Math.max(20, Math.min(100, Math.round(init / 5) * 5));
    }
    const cap = S.powerCap;
    const pct = Math.max(0, Math.min(100, ((cap - 20) / 80) * 100));
    const freq = perf.freq != null ? perf.freq : (ex && ex.freq_mhz);
    const load = perf.load != null ? perf.load : (ex && ex.load);
    const memAvail = perf.memAvailMB != null ? perf.memAvailMB : null;
    const watcherAlive = !!perf.watcherAlive;
    let ovTxt = '无';
    if (perf.override && perf.override.cap != null) {
      const remMin = Math.max(1, Math.ceil((perf.override.remaining_s || 0) / 60));
      ovTxt = perf.override.cap + '% · 剩 ' + remMin + ' 分钟';
    }
    const phases = Array.isArray(perf.phases) && perf.phases.length
      ? perf.phases.map((p) => p.start + '–' + p.end + ' → ' + p.cap + '%').join(' · ')
      : '—';
    const dur = S.powerMin;
    const opts = [[10, '10 分钟'], [30, '30 分钟'], [60, '1 小时'], [240, '4 小时'], [1440, '24 小时'], [0, '直到清除']]
      .map((o) => '<option value="' + o[0] + '"' + (String(dur) === String(o[0]) ? ' selected' : '') + '>' + o[1] + '</option>').join('');
    return '<div class="power-card" id="powerCard">' +
      '<div class="power-head"><h3>CPU 功率调节</h3><span class="muted small">处理器最大状态</span></div>' +
      '<div class="power-stats">' +
        '<div class="ps-item"><div class="ps-k">CPU 上限 (AC/DC)</div><div class="ps-v"><span id="psAc">' + (ac != null ? ac : '—') + '% / ' + (dc != null ? dc : '—') + '%</span>' + (watcherAlive ? ' <span class="ps-night" id="psNightTag">夜间</span>' : '<span class="ps-night hidden" id="psNightTag">夜间</span>') + '</div></div>' +
        '<div class="ps-item"><div class="ps-k">实际频率</div><div class="ps-v" id="psFreq">' + (freq != null ? freq + ' <small>MHz</small>' : '—') + '</div></div>' +
        '<div class="ps-item"><div class="ps-k">负载</div><div class="ps-v" id="psLoad">' + (load != null ? load + '%' : '—') + '</div></div>' +
        '<div class="ps-item"><div class="ps-k">可用内存</div><div class="ps-v" id="psMem">' + (memAvail != null ? memAvail + ' <small>MB</small>' : '—') + '</div></div>' +
      '</div>' +
      '<div class="power-sub"><span class="muted small">限频控制器</span><span id="psWatcher" class="' + (watcherAlive ? 'ok' : 'muted') + ' small">' + (watcherAlive ? '运行中' : '未运行（日间）') + '</span><span class="muted small">临时覆盖</span><span class="small" id="psOverride">' + esc(ovTxt) + '</span></div>' +
      '<div class="power-warn' + (watcherAlive ? ' hidden' : '') + '" id="powerWarn">⚠ 限频控制器未运行（日间）：限频到期不会自动恢复，需手动清除</div>' +
      '<div class="power-slider-label"><span class="muted small">立即限频</span><span class="power-value" id="capVal">' + cap + '%</span></div>' +
      '<div class="power-slider-wrap"><input type="range" id="capRange" class="power-slider" min="20" max="100" step="5" value="' + cap + '" aria-label="CPU 限频百分比" style="--pct:' + pct + '%"></div>' +
      '<div class="power-preset-row">' + [100, 70, 50, 45].map((v) => '<button class="chip-btn' + (cap === v ? ' active' : '') + '" data-cap="' + v + '">' + v + '%</button>').join('') + '</div>' +
      '<div class="power-duration-row">' +
        '<label class="muted small" for="capMin">持续</label>' +
        '<select id="capMin">' + opts + '</select>' +
        '<button class="btn primary" id="capApply">应用</button>' +
        '<button class="btn ghost" id="capClear">清除</button>' +
      '</div>' +
      '<div class="power-hint muted small" id="powerHint">' + (watcherAlive ? '应用后覆盖当前夜间档位，到期自动恢复（直到清除除外）' : '限频控制器未运行（日间）：限频到期不会自动恢复，需手动清除') + ' · 夜间计划：<span id="powerPhases">' + esc(phases) + '</span></div>' +
      '</div>';
  }

  function bindPowerCard() {
    const range = $('capRange');
    if (!range) return;
    const val = $('capVal');
    const paint = (v) => {
      const pct = Math.max(0, Math.min(100, ((v - 20) / 80) * 100));
      range.style.setProperty('--pct', pct + '%');
      if (val) val.textContent = v + '%';
      document.querySelectorAll('#powerCard .power-preset-row .chip-btn').forEach((b) => b.classList.toggle('active', parseInt(b.dataset.cap, 10) === v));
    };
    const setVal = (v) => {
      v = Math.max(20, Math.min(100, Math.round(v / 5) * 5));
      S.powerCap = v; S.powerDirty = true;
      range.value = v; paint(v);
    };
    range.addEventListener('input', () => setVal(parseInt(range.value, 10)));
    range.addEventListener('pointerdown', () => { S.powerDragging = true; });
    ['pointerup', 'pointercancel', 'touchend', 'blur'].forEach((ev) => range.addEventListener(ev, () => { S.powerDragging = false; }));
    range.addEventListener('change', () => { S.powerDragging = false; });
    document.querySelectorAll('#powerCard .power-preset-row .chip-btn').forEach((b) => b.addEventListener('click', () => setVal(parseInt(b.dataset.cap, 10))));
    $('capMin').addEventListener('change', (e) => { S.powerMin = e.target.value; });
    $('capApply').addEventListener('click', () => openPowerSheet('set'));
    $('capClear').addEventListener('click', () => openPowerSheet('clear'));
    setTimeout(refreshPowerCard, 50);
  }

  async function refreshPowerCard() {
    if (S.tab !== 'device' || S.curDevice !== 'wu' || !$('powerCard')) return;
    if (S._powerBusy) return;
    S._powerBusy = true;
    try {
      const p = await api('/api/v1/perfhub/status');
      S.perfLive = p; S.perfLiveTs = Date.now();
      if (S.tab !== 'device' || S.curDevice !== 'wu' || !$('powerCard')) return;
      if ($('psAc')) $('psAc').textContent = (p.ac != null ? p.ac : '—') + '% / ' + (p.dc != null ? p.dc : '—') + '%';
      if ($('psNightTag')) $('psNightTag').classList.toggle('hidden', !p.watcherAlive);
      if ($('psFreq')) $('psFreq').innerHTML = (p.freq != null ? p.freq + ' <small>MHz</small>' : '—');
      if ($('psLoad')) $('psLoad').textContent = (p.load != null ? p.load + '%' : '—');
      if ($('psMem')) $('psMem').innerHTML = (p.memAvailMB != null ? p.memAvailMB + ' <small>MB</small>' : '—');
      if ($('psWatcher')) { $('psWatcher').textContent = p.watcherAlive ? '运行中' : '未运行（日间）'; $('psWatcher').className = (p.watcherAlive ? 'ok' : 'muted') + ' small'; }
      let ovTxt = '无';
      if (p.override && p.override.cap != null) {
        const remMin = Math.max(1, Math.ceil((p.override.remaining_s || 0) / 60));
        ovTxt = p.override.cap + '% · 剩 ' + remMin + ' 分钟';
      }
      if ($('psOverride')) $('psOverride').textContent = ovTxt;
      if ($('powerWarn')) $('powerWarn').classList.toggle('hidden', !!p.watcherAlive);
      if ($('powerPhases')) $('powerPhases').textContent = Array.isArray(p.phases) && p.phases.length
        ? p.phases.map((x) => x.start + '–' + x.end + ' → ' + x.cap + '%').join(' · ') : '—';
      if ($('powerHint')) $('powerHint').innerHTML = (p.watcherAlive ? '应用后覆盖当前夜间档位，到期自动恢复（直到清除除外）' : '限频控制器未运行（日间）：限频到期不会自动恢复，需手动清除') + ' · 夜间计划：<span id="powerPhases">' + esc(Array.isArray(p.phases) && p.phases.length ? p.phases.map((x) => x.start + '–' + x.end + ' → ' + x.cap + '%').join(' · ') : '—') + '</span>';
      if (!S.powerDirty && !S.powerDragging && p.ac != null && $('capRange')) {
        const v = Math.max(20, Math.min(100, Math.round(p.ac / 5) * 5));
        S.powerCap = v;
        const range = $('capRange');
        range.value = v;
        range.style.setProperty('--pct', (((v - 20) / 80) * 100) + '%');
        if ($('capVal')) $('capVal').textContent = v + '%';
        document.querySelectorAll('#powerCard .power-preset-row .chip-btn').forEach((b) => b.classList.toggle('active', parseInt(b.dataset.cap, 10) === v));
      }
    } catch (e) {}
    finally { S._powerBusy = false; }
  }

  function renderDeviceDetail() {
    const d = currentDevice();
    if (!d) return;
    const m = d.metrics || {};
    const ex = (m.extra) || {};
    const tiles = [];
    const tile = (label, val, sub, pct, color) => {
      const bar = (pct !== null && pct !== undefined && !isNaN(pct)) ? '<div class="bar"><div class="bar-fill" style="width:' + Math.max(0, Math.min(100, pct)) + '%;background:' + (color || '#3B82F6') + '"></div></div>' : '';
      return '<div class="tile"><div class="tile-val">' + val + '</div><div class="tile-label">' + label + '</div>' + bar + (sub ? '<div class="tile-sub">' + esc(sub) + '</div>' : '') + '</div>';
    };
    tiles.push(tile('CPU', m.cpu != null ? fmt(m.cpu, '%', 0) : '—', ex.load ? 'load ' + ex.load : '', m.cpu, '#3B82F6'));
    if (m.mem_pct != null) tiles.push(tile('内存', fmt(m.mem_pct, '%', 0), (m.mem_used_mb != null ? Math.round(m.mem_used_mb) + ' / ' + Math.round(m.mem_total_mb) + ' MB' : ''), m.mem_pct, '#10B981'));
    if (m.temp != null) tiles.push(tile('温度', fmt(m.temp, '°C', 1), ex.temp_src ? '源: ' + ex.temp_src : '', null));
    if (m.gpu != null || m.gpu_temp != null) {
      const gv = m.gpu != null ? fmt(m.gpu, '%', 0) : fmt(m.gpu_temp, '°C', 0);
      const gs = m.gpu_temp != null && m.gpu != null ? ('GPU 温度 ' + fmt(m.gpu_temp, '°C', 1)) : '';
      tiles.push(tile('GPU', gv, gs, m.gpu, '#A855F7'));
    }
    if (ex.disk_free_gb != null) tiles.push(tile('磁盘剩余', fmt(ex.disk_free_gb, ' GB', 1), ex.disk_pct != null ? ('已用 ' + fmt(ex.disk_pct, '%', 0)) : '', ex.disk_pct != null ? 100 - ex.disk_pct : null, '#0EA5E9'));
    if (ex.battery_pct != null) tiles.push(tile('电量', fmt(ex.battery_pct, '%', 0), ex.battery_status || '', ex.battery_pct, '#10B981'));

    const extras = [];
    if (ex.source) extras.push('来源: ' + ex.source);
    if (ex.uptime_s) extras.push('运行 ' + Math.floor(ex.uptime_s / 3600) + ' 小时');
    if (ex.gpu_mem_used_mb != null) extras.push('显存 ' + ex.gpu_mem_used_mb + ' / ' + (ex.gpu_mem_total_mb || '?') + ' MB');
    if (ex.services) extras.push('服务: ' + Object.keys(ex.services).filter((k) => ex.services[k]).join(', '));
    if (ex.note) extras.push(ex.note);
    if (ex.cloud_heartbeat_ts) extras.push('云端心跳 ' + ex.cloud_heartbeat_ts);

    const hideOnWu = ['wu.cpu_cap_status', 'wu.perf_status', 'wu.cpu_cap_set', 'wu.cpu_cap_clear'];
    const actBtns = (d.actions || []).filter((a) => !(d.id === 'wu' && hideOnWu.includes(a.id))).map((a) => {
      if (a.kind === 'note') return '<div class="action-note">⛔ ' + esc(a.label) + '：' + esc(a.reason) + '</div>';
      const cls = a.kind === 'danger' ? 'danger' : (a.kind === 'control' ? 'control' : 'read');
      return '<button class="action-btn ' + cls + '" data-action="' + esc(a.id) + '"' + (a.disabled ? ' disabled title="' + esc(a.reason || '') + '"' : '') + '>' +
        '<span class="a-label">' + esc(a.label) + '</span><span class="a-desc">' + esc(a.disabled ? (a.reason || a.desc) : a.desc) + '</span></button>';
    }).join('');

    const powerHtml = d.id === 'wu' ? powerCardHtml(d, ex) : '';

    $('view-device').innerHTML =
      '<div class="detail-head"><button class="back-btn" id="detailBack">‹ 返回</button><span class="dev-badge ' + (d.online ? 'ok' : 'off') + '">' + (d.online ? '在线 · ' + timeAgo(d.last_seen) : '离线') + '</span></div>' +
      '<div class="detail-title"><span class="dev-icon big">' + (ICONS[d.icon] || '◈') + '</span><div><h2>' + esc(d.name) + '</h2><p class="muted">' + esc(d.subtitle) + '</p></div></div>' +
      '<div class="tile-grid">' + (tiles.join('') || '<div class="muted">暂无指标数据</div>') + '</div>' +
      (extras.length ? '<div class="extra-box">' + extras.map((x) => '<span class="extra-item">' + esc(x) + '</span>').join('') + '</div>' : '') +
      powerHtml +
      '<div class="detail-note">' + esc(d.notes || '') + '</div>' +
      '<div class="section-head"><h2>控制</h2></div><div class="actions-list">' + (actBtns || '<div class="muted">暂无可用动作</div>') + '</div>' +
      '<div id="actionResult" class="action-result hidden"></div>';

    const la = S.lastAction;
    if (la && la.device === d.id && (Date.now() - la.ts) < 60000 && $('actionResult')) {
      $('actionResult').textContent = la.text;
      $('actionResult').classList.remove('hidden');
    }
    $('detailBack').addEventListener('click', () => {
      if (history.state && history.state.view === 'device') history.back();
      else leaveDeviceFromHistory();
    });
    if (d.id === 'wu') bindPowerCard();
    $('view-device').querySelectorAll('[data-action]').forEach((el) => el.addEventListener('click', () => {
      const act = (d.actions || []).find((a) => a.id === el.dataset.action);
      if (!act) return;
      if (act.kind === 'read') runActionDirect(act.id);
      else openActionSheet(act.id, d.name);
    }));
  }

  // ---------------- actions & sheet ----------------
  function findAction(actionId) {
    if (!S.state) return null;
    for (const d of S.state.devices || []) {
      for (const a of d.actions || []) if (a.id === actionId) return Object.assign({ deviceId: d.id, deviceName: d.name }, a);
    }
    return null;
  }

  async function executeAction(actionId, confirm, reason, params) {
    try {
      const body = { confirm: confirm || '', reason: reason || '' };
      if (params) body.params = params;
      const res = await api('/api/v1/actions/' + encodeURIComponent(actionId), { method: 'POST', body });
      toast((res.ok ? '✓ ' : '✗ ') + (res.message || (res.ok ? '完成' : '失败')), !res.ok);
      const box = $('actionResult');
      if (box) {
        box.classList.remove('hidden');
        box.textContent = (res.ok ? '✓ ' : '✗ ') + actionId + ' · ' + (res.message || '') + (res.data ? '\n' + JSON.stringify(res.data, null, 2) : '');
      }
      S.lastAction = { device: S.curDevice, ts: Date.now(), id: actionId, text: (res.ok ? '✓ ' : '✗ ') + actionId + ' · ' + (res.message || '') + (res.data ? '\n' + JSON.stringify(res.data, null, 2) : '') };
      if (actionId === 'wu.cpu_cap_set' || actionId === 'wu.cpu_cap_clear') { S.powerCap = null; S.powerDirty = false; S.powerDragging = false; S.perfLive = null; S.perfLiveTs = 0; }
      fetchState(true);
      if (actionId === 'wu.cpu_cap_set' || actionId === 'wu.cpu_cap_clear') setTimeout(refreshPowerCard, 600);
      return res;
    } catch (e) {
      toast('动作失败: ' + e.message, true);
      return null;
    }
  }

  function runActionDirect(actionId) {
    const a = findAction(actionId);
    if (!a) return;
    executeAction(actionId, a.kind === 'read' ? '' : actionId, 'dashboard');
  }

  function openActionSheet(actionId, deviceName) {
    const a = findAction(actionId);
    if (!a) return;
    if (a.disabled) { toast(a.reason || '动作不可用', true); return; }
    S.sheet = a;
    $('sheetTitle').textContent = a.label;
    const danger = a.kind === 'danger';
    const body = [];
    body.push('<div class="sheet-target">目标设备：<b>' + esc(deviceName || a.deviceName || '') + '</b></div>');
    if (a.desc) body.push('<p class="sheet-desc">' + esc(a.desc) + '</p>');
    if (a.id === 'msi.wol') {
      const pol = (S.state.policy || {}).wol || {};
      body.push('<p class="sheet-note ' + (pol.allowed ? 'ok' : 'bad') + '">' + esc(pol.reason || '') + '</p>');
    }
    if (danger) body.push('<p class="sheet-danger">危险操作：长按下方确认按钮 1.2 秒后执行</p>');
    $('sheetBody').innerHTML = body.join('');
    const btn = $('sheetConfirm');
    btn.textContent = danger ? '长按确认' : '确认执行';
    btn.className = 'btn primary' + (danger ? ' danger hold' : '');
    btn.disabled = false;
    $('sheet').classList.remove('hidden');
    if (!history.state || history.state.view !== 'sheet') {
      try { history.pushState({ zk: 1, view: 'sheet', actionId: actionId }, '', '#sheet'); } catch (e) {}
    }
  }

  function openPowerSheet(mode) {
    const cap = S.powerCap || 100;
    const minutes = parseInt(S.powerMin || '30', 10);
    const d = currentDevice() || {};
    const perf = ((d.metrics || {}).extra || {}).perf || {};
    S.sheet = {
      id: mode === 'clear' ? 'wu.cpu_cap_clear' : 'wu.cpu_cap_set',
      label: mode === 'clear' ? '清除临时限频' : '应用 CPU 限频',
      kind: 'control',
      params: mode === 'clear' ? {} : { cap: cap, minutes: minutes },
      deviceName: 'WU 主机',
    };
    $('sheetTitle').textContent = S.sheet.label;
    let body = '<div class="sheet-target">目标设备：<b>WU 主机</b></div>';
    if (mode === 'clear') {
      body += '<p class="sheet-desc">清除临时限频覆盖（manual_cap.json），回到夜间计划档位。</p>';
    } else {
      const durTxt = minutes === 0 ? '直到清除' : (minutes >= 1440 ? '24 小时' : (minutes + ' 分钟'));
      body += '<p class="sheet-desc">将把处理器最大状态设为 <b>' + cap + '%</b>，持续 <b>' + durTxt + '</b>。</p>';
      body += '<p class="sheet-note ' + (perf.watcherAlive ? 'ok' : 'bad') + '">' + (perf.watcherAlive ? '限频控制器运行中：覆盖期间优先使用临时值；到期自动回到夜间计划档位（直到清除需手动清除）。' : '限频控制器未运行（日间）：限频立即生效，到期不会自动恢复，请记得手动清除。') + '</p>';
    }
    $('sheetBody').innerHTML = body;
    const btn = $('sheetConfirm');
    btn.textContent = mode === 'clear' ? '确认清除' : '确认应用';
    btn.className = 'btn primary';
    btn.disabled = false;
    $('sheet').classList.remove('hidden');
    if (!history.state || history.state.view !== 'sheet') {
      try { history.pushState({ zk: 1, view: 'sheet', actionId: S.sheet.id }, '', '#sheet'); } catch (e) {}
    }
  }

  function hideSheetOnly() {
    $('sheet').classList.add('hidden');
    clearHold();
    S.sheet = null;
  }

  function closeSheet(fromPop) {
    const wasSheetState = !!(history.state && history.state.view === 'sheet');
    hideSheetOnly();
    if (!fromPop && wasSheetState) {
      try { history.back(); } catch (e) {}
    }
  }

  function clearHold() {
    if (S.holdTimer) { clearTimeout(S.holdTimer); S.holdTimer = null; }
    if (S.holdRAF) { cancelAnimationFrame(S.holdRAF); S.holdRAF = null; }
    const btn = $('sheetConfirm');
    if (btn) { btn.classList.remove('holding'); btn.style.removeProperty('--hold-pct'); }
  }

  function bindSheet() {
    $('sheetClose').addEventListener('click', () => closeSheet());
    $('sheetCancel').addEventListener('click', () => closeSheet());
    document.querySelector('#sheet .sheet-backdrop').addEventListener('click', () => closeSheet());
    const btn = $('sheetConfirm');
    const fire = async () => {
      if (!S.sheet) return;
      const id = S.sheet.id;
      const params = S.sheet.params || null;
      closeSheet();
      await executeAction(id, id, 'dashboard', params);
    };
    btn.addEventListener('click', (e) => {
      if (!S.sheet) return;
      if (S.sheet.kind !== 'danger') { fire(); }
    });
    btn.addEventListener('pointerdown', (e) => {
      if (!S.sheet || S.sheet.kind !== 'danger') return;
      e.preventDefault();
      const start = Date.now();
      btn.classList.add('holding');
      const tick = () => {
        const p = Math.min(1, (Date.now() - start) / 1200);
        btn.style.setProperty('--hold-pct', (p * 100) + '%');
        if (p >= 1) { clearHold(); fire(); return; }
        S.holdRAF = requestAnimationFrame(tick);
      };
      S.holdTimer = setTimeout(() => { /* RAF 驱动 */ }, 1300);
      tick();
    });
    ['pointerup', 'pointerleave', 'pointercancel'].forEach((ev) => btn.addEventListener(ev, () => { if (!S.sheet) return; clearHold(); }));
  }

  // ---------------- monitor / charts ----------------
  function renderMonitorChips() {
    const st = S.state;
    const devs = (st.devices || []).map((d) => ({ id: d.id, name: d.name }));
    $('monDeviceChips').innerHTML = devs.map((d) =>
      '<button class="chip-btn' + (S.mon.device === d.id ? ' active' : '') + '" data-mon-dev="' + esc(d.id) + '">' + esc(d.name) + '</button>').join('');
    $('monMetricChips').innerHTML = METRICS.map((m) =>
      '<button class="chip-btn' + (S.mon.metrics.includes(m.key) ? ' active' : '') + '" data-mon-metric="' + m.key + '">' + m.label + '</button>').join('');
    $('monWindowChips').innerHTML = WINDOWS.map((w) =>
      '<button class="chip-btn' + (S.mon.window === w.k ? ' active' : '') + '" data-mon-window="' + w.k + '">' + w.l + '</button>').join('');
    $('monDeviceChips').querySelectorAll('[data-mon-dev]').forEach((el) => el.addEventListener('click', () => { S.mon.device = el.dataset.monDev; renderMonitorChips(); loadMetrics(); }));
    $('monMetricChips').querySelectorAll('[data-mon-metric]').forEach((el) => el.addEventListener('click', () => {
      const k = el.dataset.monMetric;
      const i = S.mon.metrics.indexOf(k);
      if (i >= 0) { if (S.mon.metrics.length > 1) S.mon.metrics.splice(i, 1); }
      else { if (S.mon.metrics.length >= 3) { toast('最多同时叠加 3 个指标', true); return; } S.mon.metrics.push(k); }
      renderMonitorChips(); loadMetrics();
    }));
    $('monWindowChips').querySelectorAll('[data-mon-window]').forEach((el) => el.addEventListener('click', () => { S.mon.window = el.dataset.monWindow; renderMonitorChips(); loadMetrics(); }));
  }

  async function loadMetrics() {
    if (S.tab !== 'monitor') return;
    const my = ++S.monSeq;
    try {
      const data = await api('/api/v1/metrics?device=' + encodeURIComponent(S.mon.device) + '&window=' + encodeURIComponent(S.mon.window));
      if (my !== S.monSeq || S.tab !== 'monitor') return;
      drawChart(data);
    } catch (e) {
      if (my !== S.monSeq) return;
      if (e.message !== 'unauthorized') toast('曲线加载失败: ' + e.message, true);
    }
  }

  function drawChart(data) {
    const ts = data.ts || [];
    const empty = $('chartEmpty');
    const selected = METRICS.filter((m) => S.mon.metrics.includes(m.key));
    const seriesSrc = data.series || {};
    const hasData = selected.some((m) => (seriesSrc[m.key] || []).some((v) => v !== null && v !== undefined));
    if (!ts.length || !hasData || typeof echarts === 'undefined') {
      empty.textContent = ts.length ? '该设备暂无此类指标数据（仅状态探测）' : '暂无数据（采集后自动出现）';
      $('chart').classList.add('hidden');
      $('chartStats').classList.add('hidden');
      empty.classList.remove('hidden');
      $('chartLegend').innerHTML = '';
      $('chartStats').innerHTML = '';
      if (S.chart) { S.chart.clear(); }
      return;
    }
    empty.classList.add('hidden');
    $('chart').classList.remove('hidden');
    $('chartStats').classList.remove('hidden');
    const series = selected.map((m) => ({
      name: m.label, type: 'line', showSymbol: false, smooth: 0.25, connectNulls: true,
      lineStyle: { width: 2, color: m.color }, itemStyle: { color: m.color },
      emphasis: { focus: 'series' },
      data: (seriesSrc[m.key] || []).map((v) => (v === null || v === undefined ? null : Number(v))),
    }));
    const hasPercent = selected.some((m) => m.unit === '%');
    const labels = ts.map((t) => {
      const d = new Date(t * 1000);
      const hm = String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0');
      if (data.window === '7d') return (d.getMonth() + 1) + '/' + d.getDate() + ' ' + hm;
      return hm;
    });
    if (!S.chart) {
      S.chart = echarts.init($('chart'), null, { renderer: 'canvas' });
      window.addEventListener('resize', () => { if (S.chart) S.chart.resize(); });
    }
    S.chart.setOption({
      backgroundColor: 'transparent',
      animationDuration: 300,
      grid: { left: 8, right: 12, top: 16, bottom: 8, containLabel: true },
      tooltip: {
        trigger: 'axis', confine: true, backgroundColor: '#1A1D27', borderColor: '#2A2D3A',
        textStyle: { color: '#F1F5F9', fontSize: 12 },
        axisPointer: { type: 'line', lineStyle: { color: '#475569' } },
        formatter: function (params) {
          if (!params || !params.length) return '';
          let s = '<div style="font-size:11px;color:#94A3B8;margin-bottom:4px">' + esc(labels[params[0].dataIndex] || '') + '</div>';
          params.forEach(function (p) {
            const mm = selected.find((x) => x.label === p.seriesName);
            const unit = mm ? mm.unit : '';
            const v = (p.value === null || p.value === undefined) ? '—' : p.value + unit;
            s += '<div style="display:flex;gap:8px;justify-content:space-between"><span>' + esc(p.seriesName) + '</span><b>' + esc(String(v)) + '</b></div>';
          });
          return s;
        },
      },
      xAxis: {
        type: 'category', boundaryGap: false, data: labels,
        axisLine: { lineStyle: { color: '#2A2D3A' } }, axisLabel: { color: '#94A3B8', fontSize: 10, hideOverlap: true },
        axisTick: { show: false },
      },
      yAxis: {
        type: 'value', min: 0,
        max: hasPercent ? function (v) { return Math.max(100, Math.ceil(v.max / 10) * 10); } : function (v) { return Math.ceil((v.max || 50) / 5) * 5; },
        splitLine: { lineStyle: { color: 'rgba(148,163,184,.12)' } }, axisLabel: { color: '#94A3B8', fontSize: 10 },
      },
      dataZoom: [{ type: 'inside', throttle: 50 }],
      series: series,
    }, true);
    if (data.window === '24h' || data.window === '7d') {
      // 默认显示全量；双指可缩放
    }
    $('chartLegend').innerHTML = selected.map((m) =>
      '<span class="legend-item"><i style="background:' + m.color + '"></i>' + esc(m.label) + ' (' + m.unit + ')</span>').join('');
    // 统计
    const stats = selected.map((m) => {
      const arr = (seriesSrc[m.key] || []).filter((v) => v !== null && v !== undefined).map(Number);
      if (!arr.length) return '<div class="stat-row"><b>' + m.label + '</b><span>暂无</span></div>';
      const last = arr[arr.length - 1], mn = Math.min.apply(null, arr), mx = Math.max.apply(null, arr);
      const avg = arr.reduce((a, b) => a + b, 0) / arr.length;
      return '<div class="stat-row"><b>' + m.label + '</b><span>当前 ' + last.toFixed(1) + m.unit + ' · 均 ' + avg.toFixed(1) + ' · 低 ' + mn.toFixed(1) + ' · 高 ' + mx.toFixed(1) + '</span></div>';
    });
    $('chartStats').innerHTML = stats.join('') + '<div class="muted small">共 ' + ts.length + ' 个点 · 窗口 ' + esc(data.window) + '</div>';
  }

  // ---------------- tasks ----------------
  async function loadTasks(silent) {
    try {
      const d = await api('/api/v1/jobs?limit=30');
      renderTaskList(d.jobs || []);
      renderWorkerList(d.workers || []);
    } catch (e) {
      if (e.message !== 'unauthorized' && !silent) $('taskMsg').textContent = '加载失败: ' + e.message;
    }
  }

  function renderTaskList(jobs) {
    if (!jobs.length) { $('taskList').innerHTML = '<div class="muted">暂无任务。在上方表单提交第一条算力任务。</div>'; return; }
    $('taskList').innerHTML = jobs.map((j) => {
      const r = j.result || null;
      const st = j.status || 'queued';
      let res = '';
      if (r) {
        const out = (r.stdout || '').slice(-600), err = (r.stderr || '').slice(-300);
        res = '<div class="task-result">' +
          '<div class="muted small">exit=' + esc(String(r.exit_code)) + (r.extra && r.extra.executed_on ? ' · 执行于 ' + esc(r.extra.executed_on) : '') + ' · ' + (r.ok ? '成功' : '失败') + '</div>' +
          (out ? '<pre class="task-out">' + esc(out) + '</pre>' : '') +
          (err ? '<pre class="task-out err">' + esc(err) + '</pre>' : '') + '</div>';
      }
      const canCancel = (st === 'queued' || st === 'running');
      return '<div class="task-card st-' + esc(st) + '">' +
        '<div class="task-top"><span class="task-title">' + esc(j.title) + '</span><span class="task-actions">' +
        (canCancel ? '<button class="ghost-btn task-cancel" data-cancel="' + esc(j.id) + '">取消</button>' : '') +
        '<span class="task-st st-' + esc(st) + '">' + (STATUS_LABEL[st] || st) + '</span></span></div>' +
        '<div class="task-meta"><span class="tag">目标 ' + esc(j.target) + '</span><span class="tag">' + esc(j.id) + '</span><span class="muted small">' + timeAgo(j.finished_at || j.created_at) + '</span></div>' +
        '<pre class="task-script">' + esc((j.payload && j.payload.script) || '') + '</pre>' + res + '</div>';
    }).join('');
    $('taskList').querySelectorAll('[data-cancel]').forEach((btn) => btn.addEventListener('click', async (e) => {
      e.stopPropagation();
      const id = btn.dataset.cancel;
      try {
        await api('/api/v1/jobs/' + encodeURIComponent(id) + '/cancel', { method: 'POST' });
        toast('已取消任务 ' + id);
        loadTasks(true);
      } catch (err) {
        toast('取消失败: ' + err.message, true);
      }
    }));
  }

  function renderWorkerList(workers) {
    if (!workers.length) { $('workerList').innerHTML = '<div class="muted">暂无 worker 上线。WU relay 每 2 秒轮询一次。</div>'; return; }
    $('workerList').innerHTML = workers.map((w) =>
      '<div class="worker-card"><span class="dot ' + (w.online ? 'ok' : 'bad') + '"></span>' +
      '<div class="grow"><div class="row-title">' + esc(w.worker_id) + ' <span class="muted small">' + esc(w.kind || '') + '</span></div>' +
      '<div class="muted small">能力: ' + esc((w.caps || []).join(', ')) + ' · ' + esc(w.status || '') + (w.current_job ? ' · ' + esc(w.current_job) : '') + ' · ' + timeAgo(w.last_seen) + '</div></div></div>'
    ).join('');
  }

  function bindTaskForm() {
    $('taskForm').addEventListener('submit', async (e) => {
      e.preventDefault();
      const title = $('taskTitle').value.trim();
      const script = $('taskScript').value.trim();
      const target = $('taskTarget').value;
      const timeout_s = parseInt($('taskTimeout').value || '60', 10);
      if (!title || !script) { $('taskMsg').textContent = '请填写任务标题和脚本'; return; }
      $('taskMsg').textContent = '提交中…';
      const submitBtn = $('taskForm').querySelector('button[type="submit"]');
      submitBtn.disabled = true;
      try {
        if (!S.taskKey) {
          S.taskKey = (crypto && crypto.randomUUID) ? crypto.randomUUID() : (Date.now().toString(36) + '-' + Math.random().toString(36).slice(2));
        }
        const d = await api('/api/v1/jobs', { method: 'POST', body: { title, target, script, timeout_s, idempotency_key: S.taskKey } });
        S.taskKey = null; // 成功后换新键；失败重试复用同键（服务端合并重复）
        $('taskMsg').textContent = (d.duplicate ? '已提交（重复请求已合并）：' : '已提交：') + (d.job ? d.job.id : '');
        $('taskTitle').value = '';
        $('taskScript').value = '';
        toast('任务已提交，等待 worker 领取');
        loadTasks(true);
      } catch (err) {
        $('taskMsg').textContent = '提交失败: ' + err.message;
      } finally {
        submitBtn.disabled = false;
      }
    });
    ['#taskTitle', '#taskScript', '#taskTarget', '#taskTimeout'].forEach((sel) => {
      const el = document.querySelector(sel);
      if (!el) return;
      el.addEventListener('input', () => { S.taskKey = null; });
      el.addEventListener('change', () => { S.taskKey = null; });
    });
    $('tasksRefresh').addEventListener('click', () => loadTasks(false));
  }

  // ---------------- navigation ----------------
  function switchView(viewId, keepScroll) {
    document.querySelectorAll('.view').forEach((v) => v.classList.toggle('active', v.id === viewId));
    if (!keepScroll) window.scrollTo({ top: 0, behavior: 'instant' in window ? 'instant' : 'auto' });
  }

  function switchTab(tab, opts) {
    opts = opts || {};
    if (tab === 'device') tab = 'devices';
    S.tab = tab;
    S.curDevice = null;
    document.querySelectorAll('.tab').forEach((t) => t.classList.toggle('active', t.dataset.tab === tab));
    switchView('view-' + tab, !!opts.keepScroll);
    if (!opts.fromPop) {
      try { history.replaceState({ zk: 1, view: 'tab', tab: tab }, '', location.pathname + location.search); } catch (e) {}
    }
    if (tab === 'monitor') { renderMonitorChips(); loadMetrics(); }
    if (tab === 'tasks') loadTasks(true);
    if (tab === 'devices') renderDevices();
    if (tab === 'home') renderHome();
  }

  function onPopState(e) {
    const st = e.state || {};
    if (S.sheet) hideSheetOnly();
    if (st.view === 'device' && st.id) {
      if (S.tab !== 'device' || S.curDevice !== st.id) openDevice(st.id, { fromPop: true });
      return;
    }
    if (S.tab === 'device') {
      leaveDeviceFromHistory();
    } else if (st.view === 'tab' && st.tab && st.tab !== S.tab) {
      switchTab(st.tab, { fromPop: true });
    }
  }

  async function boot() {
    showApp();
    await fetchState();
    renderMonitorChips();
    if (!S.pollTimer) S.pollTimer = setInterval(() => {
      if (document.visibilityState !== 'visible') return;
      fetchState(true); // 刷新全局状态（renderAll 已无 loadTasks 副作用）
      if (S.tab === 'tasks') loadTasks(true); // 任务列表独立刷新
      if (S.tab === 'monitor') loadMetrics();
      if (S.tab === 'device' && S.curDevice === 'wu' && !S.powerDragging) refreshPowerCard();
    }, 5000);
  }

  function init() {
    try {
      const qp = new URLSearchParams(location.search);
      if (qp.get('token')) {
        S.token = qp.get('token');
        localStorage.setItem('zk_token', S.token);
        history.replaceState(null, '', location.pathname);
      }
    } catch (e) {}
    try {
      history.replaceState({ zk: 1, view: 'tab', tab: 'home' }, '', location.pathname + location.search);
    } catch (e) {}
    try { if ('scrollRestoration' in history) history.scrollRestoration = 'manual'; } catch (e) {}
    window.addEventListener('popstate', onPopState);
    window.addEventListener('keydown', (e) => { if (e.key === 'Escape' && S.sheet) closeSheet(); });
    bindSheet();
    bindTaskForm();
    document.querySelectorAll('.tab').forEach((t) => t.addEventListener('click', () => switchTab(t.dataset.tab)));
    $('refreshBtn').addEventListener('click', async () => { const ok = await fetchState(); if (S.tab === 'tasks') loadTasks(true); if (S.tab === 'monitor') loadMetrics(); toast(ok ? '已刷新' : '刷新失败：连接中断', !ok); });
    $('loginBtn').addEventListener('click', async () => {
      const tok = $('tokenInput').value.trim();
      if (!tok) { $('loginErr').textContent = '请输入访问令牌'; return; }
      S.token = tok;
      try {
        await api('/api/v1/state');
        localStorage.setItem('zk_token', tok);
        $('loginErr').textContent = '';
        boot();
      } catch (e) {
        S.token = '';
        $('loginErr').textContent = e.message === 'unauthorized' ? '令牌无效' : ('连接失败: ' + e.message);
      }
    });
    $('tokenInput').addEventListener('keydown', (e) => { if (e.key === 'Enter') $('loginBtn').click(); });
    (async () => {
      const canBootstrap = location.protocol === 'https:' || location.hostname.endsWith('.ts.net');
      if (!S.token && canBootstrap) {
        try {
          const r = await fetch('/api/v1/bootstrap');
          if (r.ok) {
            const d = await r.json();
            if (d && d.token) { S.token = d.token; localStorage.setItem('zk_token', S.token); }
          }
        } catch (e) {}
      }
      if (S.token) {
        try { await boot(); } catch (e) { showLogin(''); }
      } else {
        showLogin('');
      }
    })();
    if ('serviceWorker' in navigator) {
      navigator.serviceWorker.register('/sw.js').catch(() => {});
    }
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
