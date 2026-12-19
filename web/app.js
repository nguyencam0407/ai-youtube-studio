(() => {
'use strict';
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const S = { csrf: null, boot: null, channels: [], videos: [], tasks: [], dash: null, logs: [], cand: [], filter: { channel: '', days: 30 },
  content: { mode: 'calendar', cal: 'month', ref: new Date(), type: '', status: '', q: '' }, taskFilter: '' };

const ST = { idea:'Idea', script:'Script', production:'Production', review:'Review', approved:'Approved', planned:'Planned', scheduled:'Scheduled', published:'Published', failed:'Failed' };
const ST_HINT = { planned:'Dự kiến đăng — CHƯA lên lịch trên YouTube', scheduled:'Đã upload và YouTube xác nhận lịch xuất bản', published:'YouTube xác nhận đã xuất bản' };
const TS = { queued:'Chờ', running:'Đang chạy', awaiting_approval:'Chờ bạn duyệt', done:'Xong', failed:'Lỗi', cancelled:'Đã hủy' };
const KIND = { idea:'Ý tưởng', script:'Kịch bản', produce:'Sản xuất', render:'Render', thumbnail:'Thumbnail', metadata:'Metadata', upload_request:'Yêu cầu upload', schedule_request:'Yêu cầu đặt lịch', other:'Khác' };
const CONN = { connected:'Đã kết nối', demo:'Demo', not_connected:'Chưa kết nối', needs_reauth:'Cần kết nối lại' };
const SYNC = { ok:'OK', error:'Lỗi', quota:'Hết quota', needs_reauth:'Cần kết nối lại', never:'Chưa đồng bộ' };

// ---------- helpers ----------
async function api(method, path, body) {
  const r = await fetch(path, { method, credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': S.csrf || '' }, body: body === undefined ? undefined : JSON.stringify(body) });
  let js = {}; try { js = await r.json(); } catch (_) {}
  if (r.status === 401 && js.code === 'login_required') { showLogin(); throw new Error('Chưa đăng nhập'); }
  if (!r.ok) { const e = new Error(js.error || ('Lỗi ' + r.status)); e.field = js.field; e.status = r.status; throw e; }
  return js;
}
const fmtDT = iso => iso ? new Date(iso).toLocaleString('vi-VN', { dateStyle: 'short', timeStyle: 'short' }) : '—';
const fmtN = n => n == null ? '—' : Number(n).toLocaleString('vi-VN');
const toLocalInput = iso => { if (!iso) return ''; const d = new Date(iso), p = n => String(n).padStart(2, '0'); return `${d.getFullYear()}-${p(d.getMonth()+1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`; };
const fromLocalInput = v => v ? new Date(v).toISOString().replace(/\.\d+Z$/, 'Z') : null;
const ymd = d => `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`;
const chById = id => S.channels.find(c => c.id === id);
const initial = t => (t || '?').trim().slice(0, 2).toUpperCase();
function avatar(c) { return `<span class="avatar">${c && c.thumbnail_url ? `<img src="${esc(c.thumbnail_url)}" alt="">` : esc(initial(c && c.title))}</span>`; }
const stTag = s => `<span class="tag st-${esc(s)}" title="${esc(ST_HINT[s] || '')}">${s === 'scheduled' ? '▶ ' : ''}${esc(ST[s] || s)}</span>`;
const typeTag = t => `<span class="tag t-${t === 'short' ? 'short' : 'long'}">${t === 'short' ? 'Shorts' : 'Video dài'}</span>`;
let toastT; function toast(msg) { const t = $('#toast'); t.textContent = msg; t.classList.remove('hidden'); clearTimeout(toastT); toastT = setTimeout(() => t.classList.add('hidden'), 4200); }
const errToast = e => toast('⚠ ' + (e.message || e));
const debounce = (fn, ms) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; };

// ---------- auth ----------
function showLogin() { $('#login').classList.remove('hidden'); $('#app').classList.add('hidden'); }
async function init() {
  const s = await fetch('/api/session', { credentials: 'same-origin' }).then(r => r.json());
  if (!s.authenticated) return showLogin();
  S.csrf = s.csrf; await start();
}
$('#loginForm').addEventListener('submit', async e => {
  e.preventDefault(); $('#loginErr').textContent = '';
  try {
    const r = await fetch('/api/login', { method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'same-origin',
      body: JSON.stringify({ email: $('#loginEmail').value, password: $('#loginPass').value }) });
    const js = await r.json(); if (!r.ok) throw new Error(js.error);
    S.csrf = js.csrf; $('#loginPass').value = ''; await start();
  } catch (err) { $('#loginErr').textContent = err.message; }
});
async function start() {
  $('#login').classList.add('hidden'); $('#app').classList.remove('hidden');
  await loadBoot(); connectSSE();
  const q = new URLSearchParams(location.search);
  if (q.get('google')) { toast(q.get('google') === 'ok' ? 'Đã kết nối Google. Hãy chọn kênh cần quản lý.' : q.get('google') === 'cancelled' ? 'Bạn đã hủy cấp quyền Google.' : 'Kết nối Google lỗi: ' + (q.get('msg') || '')); history.replaceState({}, '', '/#claude'); }
  route();
}

// ---------- data ----------
async function loadBoot() {
  const b = await api('GET', '/api/bootstrap'); S.boot = b; S.channels = b.channels;
  $('#modeLabel').textContent = b.mode === 'demo' ? 'DỮ LIỆU DEMO' : 'Multi-channel control center';
  const ban = $('#banner');
  if (b.mode === 'demo') { ban.textContent = 'Chế độ DEMO: dữ liệu mẫu, không kết nối YouTube thật.'; ban.classList.remove('hidden'); } else ban.classList.add('hidden');
  renderSidebar();
}
async function loadVideos() {
  const p = new URLSearchParams(); const f = S.content;
  if (S.filter.channel) p.set('channel', S.filter.channel); if (f.type) p.set('type', f.type); if (f.status) p.set('status', f.status); if (f.q) p.set('q', f.q);
  S.videos = (await api('GET', '/api/videos?' + p)).videos;
}
const loadTasks = async () => { S.tasks = (await api('GET', '/api/tasks')).tasks; };
const loadDash = async () => { S.dash = await api('GET', `/api/dashboard?days=${S.filter.days}` + (S.filter.channel ? '&channel=' + S.filter.channel : '')); };

// ---------- sidebar / routing ----------
function renderSidebar() {
  $('#sideChannels').innerHTML = `<div class="ch-item ${S.filter.channel ? '' : 'sel'}" data-act="filterCh" data-id=""><span class="avatar">∗</span><span class="t">Tất cả kênh</span></div>` +
    S.channels.map(c => `<div class="ch-item ${S.filter.channel === c.id ? 'sel' : ''}" data-act="filterCh" data-id="${esc(c.id)}">${avatar(c)}<span class="t">${esc(c.title)}</span><span class="tag cn-${esc(c.connection)}" title="${esc(CONN[c.connection])}">${c.connection === 'connected' ? '●' : c.connection === 'demo' ? 'D' : '○'}</span></div>`).join('') +
    `<button class="btn sm" data-act="newLocalChannel" style="margin-top:6px">+ Kênh kế hoạch</button>`;
}
const view = () => (location.hash.replace('#', '') || 'dashboard');
function route() {
  const v = ['dashboard', 'content', 'claude'].includes(view()) ? view() : 'dashboard';
  $$('.nav a').forEach(a => a.classList.toggle('active', a.dataset.nav === v));
  $$('.view').forEach(s => s.classList.toggle('hidden', s.id !== 'view-' + v));
  ({ dashboard: renderDashboard, content: renderContent, claude: renderClaude })[v]();
}
window.addEventListener('hashchange', route);
$$('.nav a').forEach(a => a.addEventListener('click', () => { location.hash = a.dataset.nav; }));

// ---------- filter bar ----------
function filterBar(extra = '') {
  return `<div class="row"><select data-chg="fChannel"><option value="">Tất cả kênh</option>${S.channels.map(c => `<option value="${esc(c.id)}" ${S.filter.channel === c.id ? 'selected' : ''}>${esc(c.title)}</option>`).join('')}</select>${extra}</div>`;
}

// ---------- DASHBOARD ----------
async function renderDashboard() {
  const el = $('#view-dashboard');
  try { await loadDash(); } catch (e) { return errToast(e); }
  const d = S.dash, k = d.kpi, nc = k.channels_connected === 0;
  const kp = (l, v, hint = '') => `<div class="kpi"><small>${l}</small><strong>${v}</strong><em>${hint}</em></div>`;
  el.innerHTML = `<div class="topbar"><div><div class="eyebrow">Tổng quan</div><h1 class="title">Dashboard</h1></div>
    ${filterBar(`<select data-chg="fDays">${[7, 30, 90, 365].map(n => `<option value="${n}" ${S.filter.days == n ? 'selected' : ''}>${n} ngày</option>`).join('')}</select><button class="btn" data-act="syncAll">⟳ Đồng bộ ngay</button>`)}</div>
    <div class="grid kpis">
      ${kp('Kênh YouTube', fmtN(k.channels), `${k.channels_connected} đã kết nối`)}
      ${kp('Đã xuất bản', fmtN(k.published), 'YouTube xác nhận')}
      ${kp('Chờ đăng', fmtN(k.waiting), 'Planned + Scheduled')}
      ${kp('Đang sản xuất', fmtN(k.in_production), `${k.ideas} ý tưởng · ${k.failed} lỗi`)}
      ${kp('Tổng lượt xem', fmtN(k.views), nc ? 'Chưa có kênh kết nối' : 'Từ YouTube Data API')}
      ${kp('Tổng đăng ký', fmtN(k.subscribers), nc ? 'Chưa có kênh kết nối' : 'Từ YouTube Data API')}</div>
    <div class="cols"><div>
      <div class="panel"><h2>Lượt xem theo ngày <small>${d.analytics_fetched_at ? 'Cập nhật ' + fmtDT(d.analytics_fetched_at) : 'Chưa có dữ liệu'}</small></h2>${chart(d.series)}
        <div class="note">${esc(d.analytics_note)}</div></div>
      <div class="panel"><h2>Tình trạng kết nối &amp; đồng bộ</h2>${channelHealth(d.channels)}</div></div>
    <div><div class="panel"><h2>Hoạt động gần đây của Claude <a href="#claude" class="muted" style="font-size:12px">Xem tất cả</a></h2>${taskList(d.recent_tasks)}</div>
      <div class="panel"><h2>Nhật ký đồng bộ</h2>${logList(d.recent_sync)}</div></div></div>`;
}
function chart(series) {
  if (!series.length) return '<div class="empty">Chưa có dữ liệu Analytics.<br>Kết nối kênh YouTube ở mục “Claude &amp; Đồng bộ” để lấy dữ liệu thật.</div>';
  const W = 700, H = 210, P = 34, max = Math.max(1, ...series.map(s => s.views)), bw = (W - P * 2) / series.length;
  const bars = series.map((s, i) => { const h = (H - P * 1.6) * s.views / max, x = P + i * bw; return `<rect x="${x + 1}" y="${H - P - h}" width="${Math.max(1, bw - 2)}" height="${h}" rx="2" fill="#4d8ef1"><title>${esc(s.day)}: ${fmtN(s.views)} lượt xem, ${s.subs >= 0 ? '+' : ''}${s.subs} đăng ký</title></rect>`; }).join('');
  const lab = [0, Math.floor(series.length / 2), series.length - 1].filter((v, i, a) => a.indexOf(v) === i).map(i => `<text x="${P + i * bw}" y="${H - 12}">${esc(series[i].day.slice(5))}</text>`).join('');
  return `<svg class="chart" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none"><text x="4" y="14">${fmtN(max)}</text><line x1="${P}" x2="${W - P}" y1="${H - P}" y2="${H - P}" stroke="#26344d"/>${bars}${lab}</svg>`;
}
function channelHealth(chs) {
  if (!chs.length) return '<div class="empty">Chưa có kênh nào.</div>';
  return `<div class="tbl"><table><tr><th>Kênh</th><th>Kết nối</th><th>Đồng bộ</th><th>Lần cuối</th></tr>${chs.map(c => `<tr><td><div class="vt">${avatar(c)}<b>${esc(c.title)}</b></div></td><td><span class="tag cn-${esc(c.connection)}">${CONN[c.connection]}</span></td>
    <td class="sy-${esc(c.sync_status)}" title="${esc(c.last_error || '')}">${SYNC[c.sync_status] || c.sync_status}</td><td>${fmtDT(c.last_synced_at)}</td></tr>`).join('')}</table></div>`;
}
function taskList(ts) {
  if (!ts.length) return '<div class="empty">Chưa có hoạt động nào từ Claude.</div>';
  return ts.map(t => `<div style="padding:8px 0;border-bottom:1px solid #1b2840"><div class="row" style="justify-content:space-between"><b>${esc(t.title)}</b><span class="tag ts-${esc(t.status)}">${TS[t.status]}</span></div>
    <small class="muted">${esc(KIND[t.kind] || t.kind)}${t.channel_title ? ' · ' + esc(t.channel_title) : ''} · ${fmtDT(t.updated_at)}${t.message ? ' · ' + esc(t.message) : ''}</small>${t.status === 'running' ? `<div class="bar"><i style="width:${t.progress}%"></i></div>` : ''}</div>`).join('');
}
function logList(ls) {
  if (!ls.length) return '<div class="empty">Chưa có lần đồng bộ nào.</div>';
  return ls.map(l => `<div style="padding:6px 0;border-bottom:1px solid #1b2840;font-size:12px"><span class="sy-${esc(l.status)}">● ${esc(l.status)}</span> ${esc(l.kind)} · ${esc(l.channel_title || '—')} · ${fmtDT(l.finished_at)}<br><span class="muted">${esc(l.detail || '')}</span></div>`).join('');
}

// ---------- CONTENT & CALENDAR ----------
async function renderContent() {
  const el = $('#view-content'), f = S.content;
  try { await loadVideos(); } catch (e) { return errToast(e); }
  el.innerHTML = `<div class="topbar"><div><div class="eyebrow">Kế hoạch &amp; xuất bản</div><h1 class="title">Nội dung &amp; Lịch đăng</h1></div>
    <div class="row"><button class="btn primary" data-act="newVideo">+ Nội dung mới</button></div></div>
    <div class="toolbar">
      <select data-chg="fChannel"><option value="">Tất cả kênh</option>${S.channels.map(c => `<option value="${esc(c.id)}" ${S.filter.channel === c.id ? 'selected' : ''}>${esc(c.title)}</option>`).join('')}</select>
      <select data-chg="cType"><option value="">Shorts + Video dài</option><option value="short" ${f.type === 'short' ? 'selected' : ''}>Shorts</option><option value="long" ${f.type === 'long' ? 'selected' : ''}>Video dài</option></select>
      <select data-chg="cStatus"><option value="">Mọi trạng thái</option>${Object.keys(ST).map(s => `<option value="${s}" ${f.status === s ? 'selected' : ''}>${ST[s]}</option>`).join('')}</select>
      <input id="cSearch" placeholder="Tìm theo tên video…" value="${esc(f.q)}" style="min-width:220px">
      <span class="seg"><button class="${f.mode === 'calendar' ? 'on' : ''}" data-act="mode" data-v="calendar">Lịch</button><button class="${f.mode === 'list' ? 'on' : ''}" data-act="mode" data-v="list">Danh sách</button></span></div>
    <div id="contentBody"></div>`;
  $('#cSearch').addEventListener('input', debounce(async e => { S.content.q = e.target.value; await loadVideos(); renderContentBody(); }, 250));
  renderContentBody();
}
function renderContentBody() { $('#contentBody').innerHTML = S.content.mode === 'list' ? listView() : calendarView(); bindDnD(); }
function listView() {
  if (!S.videos.length) return '<div class="empty">Chưa có nội dung nào khớp bộ lọc.</div>';
  return `<div class="panel tbl"><table><tr><th>Video</th><th>Kênh</th><th>Loại</th><th>Lịch đăng</th><th>Trạng thái</th><th>YouTube</th></tr>${S.videos.map(v => `<tr class="click" data-act="editVideo" data-id="${esc(v.id)}">
    <td><div class="vt">${thumb(v)}<div style="min-width:0"><b>${esc(v.title)}</b><small class="muted">${esc((v.description || '').slice(0, 70))}</small></div></div></td>
    <td>${esc(v.channel_title)}</td><td>${typeTag(v.content_type)}</td><td>${fmtDT(v.scheduled_at)}</td><td>${stTag(v.production_status)}${v.upload_state === 'uploading' ? ` <small>${v.upload_progress}%</small>` : ''}</td>
    <td>${v.youtube_video_id ? `<span class="muted">${esc(v.youtube_status || '')}</span>` : '<span class="muted">chưa upload</span>'}</td></tr>`).join('')}</table></div>`;
}
const thumb = v => v.thumbnail_url ? `<img class="thumb" src="${esc(v.thumbnail_url)}" alt="" loading="lazy">` : '<span class="thumb"></span>';
function calRange() {
  const f = S.content, r = new Date(f.ref); r.setHours(0, 0, 0, 0);
  const monday = d => { const x = new Date(d); x.setDate(x.getDate() - ((x.getDay() + 6) % 7)); return x; };
  if (f.cal === 'day') return { days: [r], title: r.toLocaleDateString('vi-VN', { dateStyle: 'full' }) };
  if (f.cal === 'week') { const s = monday(r); return { days: [...Array(7)].map((_, i) => { const d = new Date(s); d.setDate(s.getDate() + i); return d; }), title: `Tuần ${ymd(s)}` }; }
  const first = new Date(r.getFullYear(), r.getMonth(), 1), s = monday(first), n = Math.ceil(((first - s) / 864e5 + new Date(r.getFullYear(), r.getMonth() + 1, 0).getDate()) / 7) * 7;
  return { days: [...Array(n)].map((_, i) => { const d = new Date(s); d.setDate(s.getDate() + i); return d; }), title: `Tháng ${r.getMonth() + 1}/${r.getFullYear()}`, month: r.getMonth() };
}
function calendarView() {
  const f = S.content, R = calRange(), today = ymd(new Date());
  const byDay = {}, un = [];
  S.videos.forEach(v => { const t = v.scheduled_at || v.published_at; if (!t) return un.push(v); (byDay[ymd(new Date(t))] ||= []).push(v); });
  const evs = d => (byDay[ymd(d)] || []).sort((a, b) => (a.scheduled_at || '').localeCompare(b.scheduled_at || '')).map(v => ev(v)).join('');
  const heads = f.cal === 'day' ? '' : ['T2', 'T3', 'T4', 'T5', 'T6', 'T7', 'CN'].map(h => `<div class="cal-h">${h}</div>`).join('');
  const cells = R.days.map(d => `<div class="cell ${ymd(d) === today ? 'today' : ''} ${R.month != null && d.getMonth() !== R.month ? 'other' : ''}" data-drop="${ymd(d)}"><div class="dn">${f.cal === 'day' ? '' : d.getDate()}${f.cal === 'week' ? ' · ' + d.toLocaleDateString('vi-VN', { weekday: 'short' }) : ''}</div>${evs(d)}</div>`).join('');
  return `<div class="panel"><div class="row" style="justify-content:space-between;margin-bottom:12px"><div class="row"><button class="btn sm" data-act="calNav" data-v="-1">‹</button><button class="btn sm" data-act="calNav" data-v="0">Hôm nay</button><button class="btn sm" data-act="calNav" data-v="1">›</button><b style="margin-left:6px">${esc(R.title)}</b></div>
    <span class="seg">${['day', 'week', 'month'].map(m => `<button class="${f.cal === m ? 'on' : ''}" data-act="calMode" data-v="${m}">${{ day: 'Ngày', week: 'Tuần', month: 'Tháng' }[m]}</button>`).join('')}</span></div>
    <div class="cal ${f.cal}">${heads}${cells}</div>
    <div class="note" style="margin-top:12px">Kéo thả video sang ngày khác để đổi lịch kế hoạch. Video đã <b>Scheduled/Published</b> trên YouTube bị khóa (đổi lịch bằng nút “Đặt lại lịch” trong chi tiết). Màu viền: <span style="color:var(--teal)">Shorts</span> · <span style="color:var(--purple)">Video dài</span>.</div>
    ${un.length ? `<h2 style="font-size:13px;margin:14px 0 6px">Chưa có lịch (${un.length}) <small class="muted">— kéo vào một ngày để đặt lịch</small></h2><div class="unsched">${un.map(ev).join('')}</div>` : ''}</div>`;
}
function ev(v) {
  const locked = v.production_status === 'scheduled' || v.production_status === 'published';
  const t = v.scheduled_at || v.published_at;
  return `<div class="ev ${v.content_type === 'short' ? 'short' : ''} ${locked ? 'locked' : ''}" draggable="${locked ? 'false' : 'true'}" data-act="editVideo" data-id="${esc(v.id)}" data-drag="${locked ? '' : esc(v.id)}" title="${esc(v.title)}">
    <b>${t ? new Date(t).toLocaleTimeString('vi-VN', { hour: '2-digit', minute: '2-digit' }) + ' · ' : ''}${esc(v.title)}</b><small>${esc(v.channel_title)}</small><span style="display:block;margin-top:2px">${stTag(v.production_status)}</span></div>`;
}
function bindDnD() {
  $$('[data-drag]').forEach(e => { if (!e.dataset.drag) return;
    e.addEventListener('dragstart', ev => { ev.dataTransfer.setData('text/plain', e.dataset.drag); e.classList.add('dragging'); });
    e.addEventListener('dragend', () => e.classList.remove('dragging')); });
  $$('[data-drop]').forEach(c => {
    c.addEventListener('dragover', ev => { ev.preventDefault(); c.classList.add('over'); });
    c.addEventListener('dragleave', () => c.classList.remove('over'));
    c.addEventListener('drop', async ev => { ev.preventDefault(); c.classList.remove('over');
      const id = ev.dataTransfer.getData('text/plain'), v = S.videos.find(x => x.id === id); if (!v) return;
      const old = v.scheduled_at ? new Date(v.scheduled_at) : null, [y, m, d] = c.dataset.drop.split('-').map(Number);
      const nd = new Date(y, m - 1, d, old ? old.getHours() : 9, old ? old.getMinutes() : 0);
      try { await api('PATCH', '/api/videos/' + id, { scheduled_at: nd.toISOString() }); toast('Đã đổi lịch kế hoạch (chưa đặt lịch trên YouTube).'); await loadVideos(); renderContentBody(); } catch (e) { errToast(e); } }); });
}

// ---------- video editor ----------
function openModal(html) { $('#modal').innerHTML = html; $('#modalBg').classList.remove('hidden'); }
function closeModal() { $('#modalBg').classList.add('hidden'); $('#modal').innerHTML = ''; }
async function openVideo(id) {
  let v = { title: '', description: '', tags: [], content_type: 'short', production_status: 'idea', channel_id: S.filter.channel || (S.channels[0] || {}).id, made_for_kids: false, script: '', notes: '' };
  if (id) { try { v = await api('GET', '/api/videos/' + id); } catch (e) { return errToast(e); } }
  if (!S.channels.length) return toast('Hãy tạo “Kênh kế hoạch” hoặc kết nối YouTube trước.');
  const locked = ['scheduled', 'published'].includes(v.production_status), ch = chById(v.channel_id), up = v.youtube_video_id;
  const statuses = Object.keys(ST).filter(s => !['scheduled', 'published'].includes(s) || s === v.production_status);
  const canUpload = !up && ch && ch.connection === 'connected' && ['approved', 'planned', 'failed'].includes(v.production_status) && v.upload_state !== 'uploading';
  openModal(`<h2>${id ? 'Chi tiết nội dung' : 'Nội dung mới'} ${id ? stTag(v.production_status) : ''}</h2>
  <form id="vForm" class="form" data-id="${esc(id || '')}">
    <label class="full">Tiêu đề (≤100)<input name="title" maxlength="100" value="${esc(v.title)}" required><span class="fieldErr" data-e="title"></span></label>
    <label>Kênh<select name="channel_id" ${up ? 'disabled' : ''}>${S.channels.map(c => `<option value="${esc(c.id)}" ${c.id === v.channel_id ? 'selected' : ''}>${esc(c.title)} (${CONN[c.connection]})</option>`).join('')}</select></label>
    <label>Loại<select name="content_type"><option value="short" ${v.content_type === 'short' ? 'selected' : ''}>Shorts</option><option value="long" ${v.content_type === 'long' ? 'selected' : ''}>Video dài</option></select></label>
    <label>Trạng thái<select name="production_status" ${locked ? 'disabled' : ''}>${statuses.map(s => `<option value="${s}" ${s === v.production_status ? 'selected' : ''}>${ST[s]}${ST_HINT[s] ? ' — ' + ST_HINT[s] : ''}</option>`).join('')}</select></label>
    <label>Lịch đăng (giờ địa phương)<input type="datetime-local" name="scheduled_at" value="${toLocalInput(v.scheduled_at)}" ${v.production_status === 'published' ? 'disabled' : ''}></label>
    <label class="full">Mô tả<textarea name="description" rows="4" maxlength="5000">${esc(v.description)}</textarea></label>
    <label class="full">Tags (phân cách bằng dấu phẩy)<input name="tags" value="${esc((v.tags || []).join(', '))}"></label>
    <label>Thumbnail URL<input name="thumbnail_url" value="${esc(v.thumbnail_url || '')}" placeholder="https://…"></label>
    <label>File thumbnail (trong MEDIA_DIR)<input name="thumbnail_path" value="${esc(v.thumbnail_path || '')}" placeholder="thumbs/abc.jpg"></label>
    <label class="full">File video (đường dẫn tương đối trong MEDIA_DIR của máy chủ)<input name="video_file_path" value="${esc(v.video_file_path || '')}" placeholder="videos/abc.mp4"></label>
    <label class="chk"><input type="checkbox" name="made_for_kids" ${v.made_for_kids ? 'checked' : ''}> Nội dung dành cho trẻ em (khai báo với YouTube)</label>
    <label class="full">Kịch bản<textarea name="script" rows="4">${esc(v.script || '')}</textarea></label>
    <label class="full">Ghi chú<textarea name="notes" rows="2">${esc(v.notes || '')}</textarea></label>
    ${id ? `<div class="full note">YouTube: ${up ? `<a href="https://studio.youtube.com/video/${esc(v.youtube_video_id)}/edit" target="_blank" rel="noopener">${esc(v.youtube_video_id)}</a> · ${esc(v.youtube_status || '')}${v.youtube_publish_at ? ' · publishAt ' + fmtDT(v.youtube_publish_at) : ''}` : 'chưa upload'}
      · Upload: ${esc(v.upload_state)}${v.upload_state === 'uploading' ? ' ' + v.upload_progress + '%' : ''}${v.last_error ? `<br><span class="sy-error">Lỗi: ${esc(v.last_error)}</span>` : ''}${v.view_count != null ? `<br>${fmtN(v.view_count)} lượt xem · ${fmtN(v.like_count)} thích · ${fmtN(v.comment_count)} bình luận (đồng bộ ${fmtDT(v.last_youtube_sync_at)})` : ''}</div>` : ''}
    <div class="full row" style="justify-content:space-between"><div class="row">
      <button class="btn primary" type="submit">Lưu</button><button class="btn" type="button" data-act="closeModal">Đóng</button>
      ${canUpload ? `<button class="btn" type="button" data-act="uploadVideo" data-id="${esc(id)}">⬆ Upload lên YouTube</button>` : ''}
      ${up && v.production_status !== 'published' && ch && ch.connection === 'connected' ? `<button class="btn" type="button" data-act="rescheduleVideo" data-id="${esc(id)}">Đặt/đổi lịch trên YouTube</button>` : ''}</div>
      ${id ? `<button class="btn danger" type="button" data-act="deleteVideo" data-id="${esc(id)}">Xóa</button>` : ''}</div>
  </form>`);
}
$('#modal').addEventListener('submit', async e => {
  if (e.target.id !== 'vForm') return; e.preventDefault();
  const f = e.target, fd = new FormData(f), id = f.dataset.id, body = {};
  for (const [k, v] of fd.entries()) body[k] = v;
  body.made_for_kids = f.made_for_kids.checked;
  body.tags = (body.tags || '').split(',').map(s => s.trim()).filter(Boolean);
  const lockedYT = f.production_status.disabled; // scheduled/published: time changes go through YouTube
  body.scheduled_at = lockedYT || f.scheduled_at.disabled ? undefined : fromLocalInput(body.scheduled_at);
  body.thumbnail_url = body.thumbnail_url || null;
  if (f.channel_id.disabled) delete body.channel_id; if (f.production_status.disabled) delete body.production_status;
  if (body.scheduled_at === undefined) delete body.scheduled_at;
  $$('.fieldErr', f).forEach(x => x.textContent = '');
  try { id ? await api('PATCH', '/api/videos/' + id, body) : await api('POST', '/api/videos', body); closeModal(); toast('Đã lưu.'); await refreshVideos(); }
  catch (err) { const t = err.field && $(`[data-e="${err.field}"]`, f); if (t) t.textContent = err.message; else errToast(err); }
});
async function refreshVideos() { await loadBoot(); if (view() === 'content') { await loadVideos(); $('#contentBody') ? renderContentBody() : renderContent(); } else route(); }

// ---------- CLAUDE & SYNC ----------
async function renderClaude() {
  const el = $('#view-claude');
  try { await Promise.all([loadTasks(), loadBoot(), api('GET', '/api/channels').then(r => { S.cand = r.candidates; }), api('GET', '/api/sync-logs').then(r => { S.logs = r.logs; })]); } catch (e) { return errToast(e); }
  const b = S.boot, active = S.tasks.filter(t => ['running', 'queued', 'awaiting_approval'].includes(t.status));
  const hist = S.tasks.filter(t => !S.taskFilter || t.status === S.taskFilter);
  const seen = b.agent_last_seen ? (Date.now() - new Date(b.agent_last_seen) < 600000 ? 'Claude đã gọi API trong 10 phút qua' : 'Lần cuối Claude gọi API: ' + fmtDT(b.agent_last_seen)) : 'Claude chưa từng gọi API này';
  el.innerHTML = `<div class="topbar"><div><div class="eyebrow">Điều phối AI</div><h1 class="title">Claude &amp; Đồng bộ</h1></div><div class="row"><button class="btn" data-act="syncAll">⟳ Đồng bộ tất cả kênh</button></div></div>
  <div class="cols"><div>
    <div class="panel"><h2>Đang xử lý <small>${active.length} tác vụ</small></h2>${active.length ? active.map(taskCard).join('') : '<div class="empty">Claude không có tác vụ nào đang chạy.</div>'}</div>
    <div class="panel"><h2>Lịch sử tác vụ <select data-chg="tFilter" style="font-size:12px"><option value="">Tất cả</option>${Object.keys(TS).map(s => `<option value="${s}" ${S.taskFilter === s ? 'selected' : ''}>${TS[s]}</option>`).join('')}</select></h2>
      ${hist.length ? `<div class="tbl"><table><tr><th>Tác vụ</th><th>Kênh / Video</th><th>Trạng thái</th><th>Bắt đầu</th><th>Hoàn thành</th></tr>${hist.map(t => `<tr><td><b>${esc(t.title)}</b><br><small class="muted">${esc(KIND[t.kind] || t.kind)} · ${esc(t.agent_name || '')}</small>${t.error ? `<br><small class="sy-error">${esc(t.error)}</small>` : ''}</td>
        <td>${esc(t.channel_title || '—')}<br><small class="muted">${esc(t.video_title || '')}</small></td><td><span class="tag ts-${esc(t.status)}">${TS[t.status]}</span></td><td>${fmtDT(t.started_at)}</td><td>${fmtDT(t.finished_at)}</td></tr>`).join('')}</table></div>` : '<div class="empty">Chưa có tác vụ.</div>'}</div>
    <div class="panel"><h2>Nhật ký đồng bộ YouTube</h2>${S.logs.length ? `<div class="tbl"><table><tr><th>Thời gian</th><th>Kênh</th><th>Loại</th><th>Kết quả</th><th>Chi tiết</th></tr>${S.logs.slice(0, 40).map(l => `<tr><td>${fmtDT(l.finished_at)}</td><td>${esc(l.channel_title || '—')}</td><td>${esc(l.kind)}</td><td class="sy-${esc(l.status)}">${esc(l.status)}</td><td class="muted">${esc(l.detail || '')}</td></tr>`).join('')}</table></div>` : '<div class="empty">Chưa có nhật ký.</div>'}</div>
  </div><div>
    <div class="panel"><h2>Kết nối Claude</h2><div class="note"><span class="dot ${b.agent_configured ? '' : 'off'}"></span> API cho Claude: <b>${b.agent_configured ? 'đã bật' : 'chưa cấu hình AGENT_SHARED_SECRET'}</b><br>${esc(seen)}<br>Endpoint: <code>${esc(b.public_url)}/api/agent/…</code><br>Claude <b>không tự kết nối</b>: bạn phải cấu hình Claude Code/Agent gọi API này — xem <code>docs/CLAUDE_INTEGRATION.md</code>.</div></div>
    <div class="panel"><h2>Tài khoản Google <button class="btn sm primary" data-act="googleConnect" ${b.google_configured ? '' : 'disabled'}>+ Kết nối</button></h2>
      ${b.google_configured ? '' : '<div class="note" style="margin-bottom:10px">Chưa cấu hình <code>GOOGLE_CLIENT_ID/SECRET</code> trên máy chủ → trạng thái “chưa kết nối”. Xem <code>docs/GOOGLE_SETUP.md</code>.</div>'}
      ${b.accounts.length ? b.accounts.map(a => `<div style="padding:8px 0;border-bottom:1px solid #1b2840" class="row" ><div style="flex:1"><b>${esc(a.email || '(không có email)')}</b><br><small class="${a.status === 'connected' ? 'sy-ok' : 'sy-error'}">${a.status === 'connected' ? 'Đã kết nối' : a.status === 'needs_reauth' ? 'Cần kết nối lại' : 'Đã thu hồi/ngắt'}</small>${a.last_error ? `<br><small class="muted">${esc(a.last_error)}</small>` : ''}</div>
        ${a.status !== 'connected' ? `<button class="btn sm primary" data-act="googleConnect" data-hint="${esc(a.email || '')}">Kết nối lại</button>` : ''}<button class="btn sm danger" data-act="googleDisconnect" data-id="${esc(a.id)}">Ngắt</button></div>`).join('') : '<div class="muted">Chưa có tài khoản Google nào.</div>'}
      <div class="note" style="margin-top:10px">Tài khoản Google ≠ kênh YouTube. Với kênh Brand, hãy chọn đúng kênh ở màn hình chọn tài khoản của Google khi kết nối (mỗi kênh Brand kết nối một lần).</div></div>
    ${S.cand.length ? `<div class="panel"><h2>Kênh tìm thấy — chọn kênh để quản lý</h2><div class="check-list">${S.cand.map(c => `<label><input type="checkbox" data-cand="${esc(c.id)}" data-acc="${esc(c.google_account_id)}"> ${avatar(c)} <span>${esc(c.title)} <small class="muted">${esc(c.handle || '')} · ${fmtN(c.subscriber_count)} sub</small></span></label>`).join('')}</div><button class="btn primary sm" data-act="selectCands">Quản lý các kênh đã chọn</button></div>` : ''}
    <div class="panel"><h2>Kênh &amp; đồng bộ <small>chu kỳ ${b.sync_interval_min} phút</small></h2>
      ${S.channels.length ? S.channels.map(c => `<div style="padding:8px 0;border-bottom:1px solid #1b2840"><div class="row">${avatar(c)}<b style="flex:1">${esc(c.title)}</b><span class="tag cn-${esc(c.connection)}">${CONN[c.connection]}</span></div>
        <small class="muted">${esc(c.account_email || 'chưa gắn tài khoản Google')} · <span class="sy-${esc(c.sync_status)}">${SYNC[c.sync_status]}</span> · ${fmtDT(c.last_synced_at)}</small>${c.last_error ? `<br><small class="sy-error">${esc(c.last_error)}</small>` : ''}
        <div class="row" style="margin-top:6px">${c.youtube_channel_id && !c.is_demo ? `<button class="btn sm" data-act="syncCh" data-id="${esc(c.id)}">⟳ Đồng bộ</button>` : ''}
        ${!c.youtube_channel_id && !c.is_demo && S.cand.length ? `<select data-link="${esc(c.id)}"><option value="">Gắn với kênh YouTube…</option>${S.cand.map(x => `<option value="${esc(x.id)}">${esc(x.title)}</option>`).join('')}</select>` : ''}
        <button class="btn sm danger" data-act="deleteCh" data-id="${esc(c.id)}">Xóa</button></div></div>`).join('') : '<div class="muted">Chưa có kênh. Kết nối Google hoặc tạo kênh kế hoạch.</div>'}
      <button class="btn sm" style="margin-top:10px" data-act="newLocalChannel">+ Kênh kế hoạch (chưa kết nối)</button></div>
  </div></div>`;
}
function taskCard(t) {
  return `<div style="padding:10px 0;border-bottom:1px solid #1b2840"><div class="row" style="justify-content:space-between"><b>${esc(t.title)}</b><span class="tag ts-${esc(t.status)}">${TS[t.status]}</span></div>
    <small class="muted">${esc(KIND[t.kind] || t.kind)} · ${esc(t.channel_title || '—')}${t.video_title ? ' · ' + esc(t.video_title) : ''} · bắt đầu ${fmtDT(t.started_at || t.created_at)}${t.message ? ' · ' + esc(t.message) : ''}</small>
    ${t.status === 'running' ? `<div class="bar"><i style="width:${t.progress}%"></i></div>` : ''}
    ${t.status === 'awaiting_approval' ? `<div class="row" style="margin-top:8px"><button class="btn sm primary" data-act="approveTask" data-id="${esc(t.id)}">Duyệt &amp; thực hiện</button><button class="btn sm" data-act="rejectTask" data-id="${esc(t.id)}">Từ chối</button>${t.payload && t.payload.scheduled_at ? `<small>Giờ đăng: ${fmtDT(t.payload.scheduled_at)}</small>` : ''}</div>` : ''}</div>`;
}

// ---------- events ----------
document.addEventListener('click', async ev => {
  const a = ev.target.closest('[data-act]'); if (!a) { if (ev.target.id === 'modalBg') closeModal(); return; }
  const act = a.dataset.act, id = a.dataset.id;
  try {
    switch (act) {
      case 'logout': await api('POST', '/api/logout'); location.reload(); break;
      case 'filterCh': S.filter.channel = id; renderSidebar(); route(); break;
      case 'mode': S.content.mode = a.dataset.v; renderContentBody(); $$('.seg button[data-act=mode]').forEach(b => b.classList.toggle('on', b.dataset.v === S.content.mode)); break;
      case 'calMode': S.content.cal = a.dataset.v; renderContentBody(); break;
      case 'calNav': { const f = S.content, v = +a.dataset.v; if (!v) f.ref = new Date(); else { const d = new Date(f.ref); if (f.cal === 'month') d.setMonth(d.getMonth() + v); else d.setDate(d.getDate() + v * (f.cal === 'week' ? 7 : 1)); f.ref = d; } renderContentBody(); break; }
      case 'newVideo': openVideo(null); break;
      case 'editVideo': if (!ev.target.closest('a')) openVideo(id); break;
      case 'closeModal': closeModal(); break;
      case 'deleteVideo': if (confirm('Xóa nội dung này khỏi hệ thống? (Video đã có trên YouTube sẽ không bị xóa trên YouTube.)')) { await api('DELETE', '/api/videos/' + id); closeModal(); await refreshVideos(); } break;
      case 'uploadVideo': if (confirm('Upload video này lên YouTube? Video được tải lên ở chế độ riêng tư' + ' (và đặt lịch nếu có giờ đăng trong tương lai).')) { await api('POST', `/api/videos/${id}/upload`, {}); closeModal(); toast('Đã bắt đầu upload.'); await refreshVideos(); } break;
      case 'rescheduleVideo': { const f = $('#vForm'), v = fromLocalInput(f.scheduled_at.value); if (!v) return toast('Hãy chọn giờ đăng ở ô "Lịch đăng".'); if (confirm('Đặt lịch xuất bản trên YouTube lúc ' + fmtDT(v) + '?')) { const r = await api('POST', `/api/videos/${id}/schedule`, { scheduled_at: v }); toast('YouTube xác nhận: ' + r.production_status); closeModal(); await refreshVideos(); } break; }
      case 'syncAll': await api('POST', '/api/sync/all'); toast('Đang đồng bộ tất cả kênh…'); break;
      case 'syncCh': await api('POST', `/api/channels/${id}/sync`); toast('Đang đồng bộ kênh…'); break;
      case 'deleteCh': if (confirm('Xóa kênh này khỏi hệ thống?')) { await api('DELETE', '/api/channels/' + id); await loadBoot(); route(); } break;
      case 'newLocalChannel': { const t = prompt('Tên kênh kế hoạch (chưa kết nối YouTube):'); if (t && t.trim()) { await api('POST', '/api/channels', { title: t.trim() }); await loadBoot(); route(); } break; }
      case 'googleConnect': { const r = await api('POST', '/api/google/connect', { login_hint: a.dataset.hint || undefined }); location.href = r.url; break; }
      case 'googleDisconnect': if (confirm('Ngắt kết nối tài khoản Google này? Token sẽ bị thu hồi và xóa.')) { await api('POST', `/api/google/accounts/${id}/disconnect`); route(); } break;
      case 'selectCands': { const by = {}; $$('[data-cand]:checked').forEach(c => (by[c.dataset.acc] ||= []).push(c.dataset.cand)); if (!Object.keys(by).length) return toast('Chưa chọn kênh nào.'); for (const [acc, ids] of Object.entries(by)) await api('POST', '/api/channels/select', { account_id: acc, channel_ids: ids }); await loadBoot(); toast('Đã thêm kênh. Bấm "Đồng bộ" để lấy dữ liệu.'); route(); break; }
      case 'approveTask': if (confirm('Duyệt và thực hiện yêu cầu này? Thao tác sẽ tác động tới YouTube thật.')) { await api('POST', `/api/tasks/${id}/approve`); toast('Đã duyệt.'); route(); } break;
      case 'rejectTask': await api('POST', `/api/tasks/${id}/reject`); route(); break;
    }
  } catch (e) { errToast(e); }
});
document.addEventListener('change', async ev => {
  const t = ev.target, c = t.dataset.chg;
  try {
    if (c === 'fChannel') { S.filter.channel = t.value; renderSidebar(); route(); }
    else if (c === 'fDays') { S.filter.days = +t.value; renderDashboard(); }
    else if (c === 'cType') { S.content.type = t.value; await loadVideos(); renderContentBody(); }
    else if (c === 'cStatus') { S.content.status = t.value; await loadVideos(); renderContentBody(); }
    else if (c === 'tFilter') { S.taskFilter = t.value; renderClaude(); }
    else if (t.dataset.link && t.value) { if (confirm('Gắn kênh kế hoạch với kênh YouTube này? Video của kênh kế hoạch sẽ được chuyển sang.')) { await api('POST', `/api/channels/${t.dataset.link}/link`, { candidate_id: t.value }); await loadBoot(); route(); } }
  } catch (e) { errToast(e); }
});

// ---------- realtime (SSE) ----------
let es, pending = new Set();
const flush = debounce(async () => {
  const p = [...pending]; pending.clear();
  if (p.includes('channels') || p.includes('accounts') || p.includes('sync')) await loadBoot().catch(() => {});
  const v = view();
  if (v === 'dashboard') renderDashboard(); else if (v === 'claude') { if (!document.activeElement || !['SELECT', 'INPUT'].includes(document.activeElement.tagName)) renderClaude(); }
  else if (v === 'content' && ($('#modalBg').classList.contains('hidden'))) { await loadVideos().catch(() => {}); if ($('#contentBody')) renderContentBody(); }
}, 400);
function connectSSE() {
  if (es) es.close();
  es = new EventSource('/api/events');
  es.onopen = () => { $('#liveDot').classList.remove('off'); $('#liveText').textContent = 'Realtime: đang nhận sự kiện'; };
  es.onerror = () => { $('#liveDot').classList.add('off'); $('#liveText').textContent = 'Mất kết nối realtime, đang thử lại…'; };
  ['videos', 'tasks', 'channels', 'accounts', 'sync', 'upload', 'agent'].forEach(t => es.addEventListener(t, e => {
    pending.add(t === 'upload' || t === 'agent' ? 'tasks' : t);
    if (t === 'upload') { const d = JSON.parse(e.data).data; const bar = $('#vForm'); if (bar) {/* modal open: leave untouched */} else toast(`Upload ${d.progress}%`); }
    flush();
  }));
}
init();
})();
