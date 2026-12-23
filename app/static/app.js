import { recordProjectOpen } from './recent-projects.js';

/* 扒谱练习台 · 本地版 —— 前端（原生 JS，无框架）
   页面就两条路由（用 # 锚点切）：
     #/            曲库首页：上传 + 歌曲列表 + 模型占用
     #/song/<id>   单曲页：分析进度 → 分轨播放器（和弦谱 / 波形、改和弦、调性、变调夹、循环、导出）
*/

/* ============================== 常量 & 小工具 ============================== */
const NOTE = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B'];
const TRACK_KEYS = ['vocals', 'drums', 'bass', 'guitar', 'piano', 'other'];
const TRACK_META = {
  vocals: { cn: '人声', color: '#ff7ab6' },
  drums: { cn: '鼓', color: '#ffb454' },
  bass: { cn: '贝斯', color: '#6c8cff' },
  guitar: { cn: '吉他', color: '#f1c3e8' },
  piano: { cn: '钢琴', color: '#b08cff' },
  other: { cn: '其他', color: '#8b9bb0' },
};
const LOW_CONF = 0.6;          // 低于这个概率就黄底提示（只提示，不拦着改）
const STEPS = [
  { key: 'prepare', label: '准备音频', sub: '统一转成 44.1kHz 双声道 wav' },
  { key: 'separate', label: '拆分 6 条音轨', sub: 'Demucs：人声 / 鼓 / 贝斯 / 吉他 / 钢琴 / 其他' },
  { key: 'chords', label: '识别和弦', sub: 'CREMA 神经模型逐帧听和弦，保留 sus2/sus4/7 等色彩' },
  { key: 'beats', label: '找节拍和重拍', sub: 'beat_this：推出 BPM、拍号、小节线' },
  { key: 'aggregate', label: '合成小节 + 调性', sub: '每小节定和弦、算调性、保存结果' },
];
const STAGE_INDEX = { prepare: 0, separate: 1, chords: 2, beats: 3, aggregate: 4, done: 5, queued: -1, pending: -1 };
const DEG_CHROM = ['I', '♭II', 'II', '♭III', 'III', 'IV', '♯IV', 'V', '♭VI', 'VI', '♭VII', 'VII'];
const DEG_MAJOR = { 0: 'I', 2: 'II', 4: 'III', 5: 'IV', 7: 'V', 9: 'VI', 11: 'VII' };
const DEG_MINOR = { 0: 'I', 2: 'II', 3: 'III', 5: 'IV', 7: 'V', 8: 'VI', 10: 'VII' };
// 和弦性质选项（后缀与后端 server.py 的 CHORD_RE 保持一致；minor 决定级数罗马数字大小写）
const CHORD_QUALITIES = [
  { key: 'maj', suffix: '', label: '大三', minor: false },
  { key: 'min', suffix: 'm', label: '小三', minor: true },
  { key: 'sus2', suffix: 'sus2', label: 'sus2 挂二', minor: false },
  { key: 'sus4', suffix: 'sus4', label: 'sus4 挂四', minor: false },
  { key: '7', suffix: '7', label: '7 属七', minor: false },
  { key: 'maj7', suffix: 'maj7', label: 'maj7 大七', minor: false },
  { key: 'm7', suffix: 'm7', label: 'm7 小七', minor: true },
  { key: 'dim', suffix: 'dim', label: 'dim 减', minor: true },
  { key: 'aug', suffix: 'aug', label: 'aug 增', minor: false },
  { key: 'dim7', suffix: 'dim7', label: 'dim7 减七', minor: true },
  { key: 'm7b5', suffix: 'm7b5', label: 'm7b5 半减七', minor: true },
];
const DEG_SUFFIX = { '': '', 'm': '', 'm7': '7', 'sus2': 'sus2', 'sus4': 'sus4', '7': '7', 'maj7': 'maj7', 'dim': 'dim', 'aug': 'aug', 'dim7': 'dim7', 'm7b5': 'm7b5' };

const app = document.getElementById('app');
const $ = (sel, root = document) => root.querySelector(sel);

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
function fmtTime(sec) {
  sec = Math.max(0, Number(sec) || 0);
  const m = Math.floor(sec / 60), s = Math.floor(sec % 60);
  return m + ':' + String(s).padStart(2, '0');
}
function fmtKey(k) {
  if (!k) return '—';
  const [r, mode] = k.split(' ');
  return r + ' ' + (mode === 'major' ? '大调' : '小调');
}
function parseChord(ch) {
  if (!ch || ch === 'N') return null;
  const m = /^([A-G]#?)(maj7|m7b5|sus2|sus4|dim7|m7|dim|aug|m|7)?$/.exec(ch);
  if (!m) return null;
  const suffix = m[2] || '';
  const minor = !!(CHORD_QUALITIES.find(q => q.suffix === suffix) || {}).minor;
  return { root: NOTE.indexOf(m[1]), suffix, minor };
}
function splitChord(ch) {
  if (!ch || ch === 'N') return { root: null, suffix: null };
  const m = /^([A-G]#?)(maj7|m7b5|sus2|sus4|dim7|m7|dim|aug|m|7)?$/.exec(ch);
  if (!m) return { root: null, suffix: null };
  return { root: m[1], suffix: m[2] || '' };
}
function degreeOf(chord, keyName) {
  const pc = parseChord(chord);
  if (!pc || !keyName) return '—';
  const [kroot, kmode] = keyName.split(' ');
  const off = (pc.root - NOTE.indexOf(kroot) + 12) % 12;
  const table = kmode === 'major' ? DEG_MAJOR : DEG_MINOR;
  const d = table[off] || DEG_CHROM[off];
  const roman = pc.minor ? d.toLowerCase() : d;
  const suf = Object.prototype.hasOwnProperty.call(DEG_SUFFIX, pc.suffix) ? DEG_SUFFIX[pc.suffix] : pc.suffix;
  return roman + suf;
}
function shapeChord(chord, capo) {
  const pc = parseChord(chord);
  if (!pc) return 'N';
  return NOTE[(pc.root - (capo || 0) + 120) % 12] + pc.suffix;
}
function shapeKey(keyName, capo) {
  const [r, mode] = keyName.split(' ');
  return NOTE[(NOTE.indexOf(r) - (capo || 0) + 120) % 12] + ' ' + mode;
}

async function api(path, opts) {
  const r = await fetch(path, opts);
  let data = null;
  try { data = await r.json(); } catch (e) { /* 非 JSON 响应 */ }
  if (!r.ok) throw new Error((data && data.error) || ('请求失败（' + r.status + '）'));
  return data;
}
function toast(msg, isErr) {
  const root = $('#toast-root'); if (!root || !msg) return;
  const el = document.createElement('div');
  el.className = 'toast' + (isErr ? ' err' : '');
  el.textContent = msg;
  root.appendChild(el);
  setTimeout(() => el.remove(), 2400);
}

/* ============================== 全局状态 ============================== */
const S = {
  route: 'home', screen: 'home', songId: null, song: null,
  songs: [], uploading: false,
  view: 'chord', peaks: null, waveGeom: null, tabPattern: 'arp5321',
  waveBars: 8, waveWin: null, playbackRequest: 0,
  melody: null, showMelody: true, melCurNote: null, tabMelody: true,
  overrides: { bars: {}, bars2: {}, key_locked: null, capo: 0, show_shape: false },
  keyCandidates: [], effectiveScore: null, dismissedCandidate: null,
  rate: 1.0, semitones: 0, masterVol: 0.8, tracks: {},
  playing: false, pos: 0, activeBar: null, editingBar: null,
  loop: { a: null, b: null, on: false },
  drawerOpen: true,
  pollTimer: null, homeTimer: null, elapsedTimer: null, raf: null,
  progressBase: -1, progressBaseAt: 0,
  cleanupFns: [],
};

/* 播放引擎（Signalsmith Stretch：每条分轨一个 AudioWorklet 节点，同一时刻排程保证对齐） */
const A = { ctx: null, master: null, nodes: {}, gains: {}, tokens: 0, ready: false, inputTime: 0 };

/* ============================== 路由 ============================== */
function cleanupPlayer() {
  closePicker();
  closeMelodyPicker();
  S.playbackRequest++;
  S.waveDragging = false;
  S.playing = false;
  stopMelodyPlay();
  if (S.previewCtx) { S.previewCtx.close().catch(()=>{}); S.previewCtx=null; }
  for (const fn of S.cleanupFns) { try { fn(); } catch (e) {} }
  S.cleanupFns = [];
  stopTicker();
  teardownAudio();
}
function stopHomePoll() { if (S.homeTimer) { clearInterval(S.homeTimer); S.homeTimer = null; } }
function route() {
  cleanupPlayer();
  stopHomePoll();
  if (S.pollTimer) { clearInterval(S.pollTimer); S.pollTimer = null; }
  if (S.elapsedTimer) { clearInterval(S.elapsedTimer); S.elapsedTimer = null; }
  const m = /^#\/song\/([A-Za-z0-9_-]+)/.exec(location.hash || '');
  if (!location.pathname.startsWith('/library')) {
    if (m) location.replace('/library'+location.search+location.hash);
    else openLaunch();
    return;
  }
  if (m) openSong(m[1]); else openHome();
}

function settingsButton() {
  return '<button type="button" class="btn ghost settings-icon" data-open-settings aria-haspopup="dialog" aria-label="设置" title="设置"><span aria-hidden="true">⚙</span></button>';
}

async function openLaunch() {
  S.screen='launch';
  const {renderLaunch}=await import('/static/launch.js?v=13');
  if(S.screen!=='launch') return;
  const dispose=renderLaunch(app, settingsButton());
  S.cleanupFns.push(dispose);
  bindFileUpload();
}

/* ============================== 曲库与上传 ============================== */
async function openHome() {
  S.route = 'home'; S.screen = 'home'; S.songId = null; S.song = null; S.peaks = null;
  S.librarySnapshot = null;
  renderHomeShell();
  try { await refreshSongList(); } catch (e) { const b = $('#lib-list'); if (b) b.innerHTML = `<div class="err-text">读取曲库失败：${esc(e.message)}</div>`; }
  S.homeTimer = setInterval(() => { if (S.screen === 'home') refreshSongList().catch(() => {}); }, 1600);
}

function renderHomeShell() {
  app.innerHTML = `
  <header class="topbar library-topbar">
    <a class="brand detap-brand" href="/" aria-label="DeTap 启动页">
      <img src="/static/brand/detap-wordmark.svg" alt="DeTap" width="104" height="31">
    </a>
    <div class="tb-right"><button class="btn ghost" id="btn-sysinfo-home">模型与占用</button>${settingsButton()}</div>
  </header>
  <main class="home-main">
    <section class="lib-card" id="library">
      <div class="sec-head library-head">
        <h1>曲库</h1>
        <div class="library-search">
          <input id="lib-search" type="search" aria-label="搜索曲库" placeholder="搜索曲名、文件名或调性">
          <span class="muted small" id="lib-count"></span>
        </div>
        <img class="library-guide" src="/static/brand/shenzhi-card-welcome.webp" width="132" height="132" alt="">
      </div>
      <div id="dropzone" class="library-dropzone">
      <div class="library-upload">
        <input type="file" id="file-input" accept="audio/*,video/mp4,video/webm,.mkv" hidden>
        <button type="button" class="btn" id="btn-pick">＋ 上传音视频</button><span class="muted small">也可拖入文件</span>
        <div class="up-progress" id="up-progress" hidden><div class="bar"><i id="up-bar"></i></div><div class="small muted" id="up-text"></div></div>
      </div>
      <div class="lib-grid" id="lib-list"><div class="empty-tip">正在读取曲库…</div></div>
      </div>
    </section>
  </main>`;

  bindFileUpload();
  $('#btn-sysinfo-home').addEventListener('click', openSysinfoModal);
  $('#lib-search').value = S.libraryQuery || '';
  $('#lib-search').addEventListener('input', e => { S.libraryQuery = e.target.value; renderSongList(); });
}

function bindFileUpload() {
  const dz = $('#dropzone'), fi = $('#file-input');
  $('#btn-pick').addEventListener('click', e => { e.stopPropagation(); fi.click(); });
  fi.addEventListener('change', () => { if (fi.files && fi.files[0]) uploadFile(fi.files[0]); fi.value = ''; });
  ['dragenter', 'dragover'].forEach(ev => dz.addEventListener(ev, e => { e.preventDefault(); dz.classList.add('drag'); }));
  ['dragleave', 'drop'].forEach(ev => dz.addEventListener(ev, e => { e.preventDefault(); dz.classList.remove('drag'); }));
  dz.addEventListener('drop', e => { const f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0]; if (f) uploadFile(f); });
}

const searchText = value => String(value ?? '').normalize('NFKC').toLowerCase();

async function refreshSongList() {
  const data = await api('/api/songs');
  const songs = data.songs || [];
  const snapshot = JSON.stringify(songs);
  if (S.screen !== 'home' || snapshot === S.librarySnapshot) return;
  S.librarySnapshot = snapshot;
  S.songs = songs;
  S.libraryIndex = S.songs.map(song => [song, searchText([song.title, song.filename, song.id, song.summary?.key].join(' '))]);
  renderSongList();
}
function renderSongList() {
  const box = $('#lib-list'); if (!box) return;
  const query = searchText(S.libraryQuery).trim().split(/\s+/).filter(Boolean);
  const songs = (S.libraryIndex || []).filter(([, text]) => query.every(term => text.includes(term))).map(([song]) => song);
  const cnt = $('#lib-count'); if (cnt) cnt.textContent = `${songs.length} / ${S.songs?.length || 0} 首`;
  if (!songs.length) {
    box.innerHTML = query.length ? `
      <div class="library-empty library-no-results">
        <div><h2>没有匹配的歌曲</h2><p>换个曲名、文件名或调性试试。</p></div>
        <img src="/static/brand/shenzhi-card-progress.webp" alt="" width="320" height="320">
      </div>` : `
      <div class="library-empty">
        <div><h2>导入第一首歌</h2><p>把音频或视频拖到曲库，就可以开始扒谱。</p></div>
        <img src="/static/brand/shenzhi-import.png" alt="" width="1254" height="1254">
      </div>`;
    return;
  }
  const ACTIVE = ['queued', 'prepare', 'separate', 'chords', 'beats', 'aggregate'];
  box.innerHTML = songs.map(s => {
    const active = ACTIVE.includes(s.status);
    let status = '';
    if (s.status === 'done') {
      const sm = s.summary || {};
      status = `<div class="row">${sm.bpm ? `<span class="chip">${sm.bpm} BPM</span>` : ''}${sm.key ? `<span class="chip">${esc(fmtKey(sm.key))}</span>` : ''}${sm.meter ? `<span class="chip">${esc(sm.meter)}</span>` : ''}${sm.n_bars ? `<span class="chip">${sm.n_bars} 小节</span>` : ''}</div>`;
    } else if (s.status === 'error') {
      status = '<div class="row"><span class="err-text">分析失败</span><span class="muted small">点开看原因或重试</span></div>';
    } else if (active) {
      const pc = Number(s.percent) || 0;
      status = `<div class="row"><div class="mini-bar"><i style="width:${pc}%"></i></div><span class="mono small">${pc.toFixed(0)}%</span></div>
        <div class="muted small" style="margin-top:3px">${esc(s.message || '分析中…')}</div>`;
    } else {
      status = `<div class="row"><span class="muted">${esc(s.message || '还没分析 · 打开后自动开始')}</span></div>`;
    }
    const btnLabel = s.status === 'done' ? '打开' : (s.status === 'error' ? '查看原因' : (active ? '查看进度' : '打开并分析'));
    const art = s.status === 'done' ? (s.id.charCodeAt(s.id.length - 1) % 2 ? 'loop' : 'ready')
      : (active || s.status === 'error' ? 'progress' : 'welcome');
    return `<div class="song-card" data-id="${esc(s.id)}" data-art="${art}">
      <div class="song-card-copy">
        <div class="song-title">${esc(s.title)}</div>
        <div class="song-meta"><span>${s.duration ? fmtTime(s.duration) : '—'}</span>${s.origin === 'seed' ? '<span>验证曲库</span>' : ''}</div>
        <div class="song-status">${status}</div>
      </div>
      <div class="song-card-art"><img src="/static/brand/shenzhi-card-${art}.webp" width="320" height="320" alt=""></div>
      <div class="song-actions">
        <button class="btn-sm ghost" data-act="del">删除</button>
        <button class="btn-sm" data-act="open">${btnLabel}</button>
      </div>
    </div>`;
  }).join('');
  box.querySelectorAll('.song-card').forEach(card => {
    const id = card.dataset.id;
    card.addEventListener('click', e => {
      const act = e.target.closest('[data-act]');
      if (act && act.dataset.act === 'del') { e.stopPropagation(); deleteSong(id); return; }
      location.hash = '#/song/' + id;
    });
  });
}

async function deleteSong(id) {
  const s = (S.songs || []).find(x => x.id === id);
  if (!s) return;
  if (!confirm(`删除《${s.title}》？原曲和 6 条分轨文件都会从本机删掉。`)) return;
  try { await api('/api/songs/' + encodeURIComponent(id), { method: 'DELETE' }); toast('已删除《' + s.title + '》'); await refreshSongList(); }
  catch (e) { toast('删除失败：' + e.message, true); }
}

function uploadFile(file) {
  if (S.uploading || $('#upload-project')) return;
  const dialog = document.createElement('dialog');
  dialog.id = 'upload-project';
  dialog.className = 'modal upload-project';
  dialog.setAttribute('aria-labelledby', 'project-heading');
  dialog.innerHTML = `
  <header class="project-header">
    <img src="/static/brand/detap-icon.svg" alt="" width="24" height="24">
    <h2 id="project-heading">创建项目</h2>
  </header>
  <div class="project-content">
  <form>
    <label>项目名称<input id="project-name" name="title" maxlength="160" required></label>
    <div class="project-location">
      <label for="project-folder">保存到</label>
      <div class="project-path"><input id="project-folder" name="folder" aria-label="项目保存路径" placeholder="默认曲库目录" aria-describedby="project-location-message"><button type="button" class="btn ghost" id="browse-folder" hidden>浏览</button></div>
    </div>
    <small id="project-location-message" class="muted">项目会在所选文件夹下新建独立目录。</small>
    <div class="project-actions"><button type="button" class="btn ghost" id="cancel-project">取消</button><button type="submit" class="btn">开始分析</button></div>
  </form>
  <div class="project-art"><img src="/static/brand/shenzhi-import.png" alt=""></div>
  </div>`;
  document.body.appendChild(dialog);
  const form = dialog.querySelector('form');
  const title = form.elements.title;
  const folder = form.elements.folder;
  const browse = $('#browse-folder');
  title.value = file.name.replace(/\.[^.]+$/, '');
  dialog.addEventListener('close',()=>dialog.remove(),{once:true});
  $('#cancel-project').onclick = () => dialog.close();
  dialog.showModal();
  title.select();
  api('/api/project-defaults').then(result => {
    if (!dialog.open) return;
    if (!folder.value) folder.value = result.folder || '';
    folder.readOnly = !result.canChooseFolder;
    browse.hidden = !result.canChooseFolder;
    folder.dataset.default = result.folder || '';
  }).catch(()=>{});
  browse.onclick = async () => {
    browse.disabled = true;
    try {
      const result = await api('/api/project-folder',{method:'POST'});
      if (result.folder) folder.value = result.folder;
    } catch (error) {
      const status = dialog.querySelector('#project-location-message');
      if (status) status.textContent = error.message;
    } finally { browse.disabled = false; }
  };
  form.addEventListener('submit',e=>{
    e.preventDefault();
    const name=title.value.trim();
    if (!name) { title.focus(); return; }
    const path=folder.value.trim();
    dialog.close();
    startUpload(file,name,path===folder.dataset.default?'':path);
  });
}

function startUpload(file,title,folder) {
  S.uploading = true;
  const box = $('#up-progress'), bar = $('#up-bar'), txt = $('#up-text');
  if (box) box.hidden = false;
  if (bar) bar.style.width = '0%';
  if (txt) txt.textContent = `正在上传《${file.name}》…`;
  const xhr = new XMLHttpRequest();
  const q = new URLSearchParams({name:file.name,title,folder});
  xhr.open('POST', '/api/upload?' + q);
  xhr.upload.onprogress = e => {
    if (!e.lengthComputable) return;
    const pc = Math.round(e.loaded / e.total * 100);
    if (bar) bar.style.width = pc + '%';
    if (txt) txt.textContent = `正在上传《${file.name}》… ${pc}%`;
  };
  xhr.onload = () => {
    S.uploading = false;
    if (xhr.status === 200) {
      try {
        const r = JSON.parse(xhr.responseText);
        if (S.screen==='launch') location.assign('/library#/song/'+r.id);
        else location.hash = '#/song/' + r.id;
        return;
      } catch (e) {}
    }
    let msg = '上传失败（' + xhr.status + '）';
    try { msg = JSON.parse(xhr.responseText).error || msg; } catch (e) {}
    if (txt) txt.innerHTML = `<span class="err-text">${esc(msg)}</span>`;
    toast(msg, true);
  };
  xhr.onerror = () => { S.uploading = false; if (txt) txt.textContent = '上传失败：连接断了，或服务没在运行'; toast('上传失败', true); };
  xhr.send(file);
}

/* ============================== 分析进度页 / 错误页 ============================== */
function progressTopbar() {
  return `<header class="topbar analysis-topbar">
    <a class="brand detap-brand" href="/" aria-label="DeTap 启动页"><img src="/static/brand/detap-wordmark.svg" alt="DeTap" width="104" height="31"></a>
    <div class="tb-right"><button class="btn ghost" id="btn-back">← 曲库</button>${settingsButton()}</div>
  </header>`;
}

async function openSong(id) {
  S.route = 'song'; S.screen = 'progress'; S.songId = id; S.song = null; S.peaks = null;
  let data;
  try { data = await api('/api/songs/' + encodeURIComponent(id)); }
  catch (e) { renderErrorPage('打不开这首歌', e.message); return; }
  if (S.route !== 'song' || S.songId !== id) return;
  recordProjectOpen(id);
  S.song = data;
  if (data.analysis && data.progress && data.progress.stage !== 'error') enterPlayer();
  else if (data.progress && data.progress.stage === 'error') renderAnalyzeError();
  else {
    renderProgressPage();
    S.pollTimer = setInterval(pollSongDetail, 900);
    S.elapsedTimer = setInterval(() => { if (S.screen === 'progress') updateProgressUI(); }, 500);
  }
}

async function pollSongDetail() {
  if (S.screen !== 'progress') { if (S.pollTimer) { clearInterval(S.pollTimer); S.pollTimer = null; } return; }
  try {
    const data = await api('/api/songs/' + encodeURIComponent(S.songId));
    if (S.route !== 'song' || S.songId !== data.meta.id) return;
    S.song = data;
    if (data.analysis && data.progress.stage !== 'error') {
      clearInterval(S.pollTimer); S.pollTimer = null;
      if (S.elapsedTimer) { clearInterval(S.elapsedTimer); S.elapsedTimer = null; }
      enterPlayer();
    } else if (data.progress.stage === 'error') {
      clearInterval(S.pollTimer); S.pollTimer = null;
      if (S.elapsedTimer) { clearInterval(S.elapsedTimer); S.elapsedTimer = null; }
      renderAnalyzeError();
    } else updateProgressUI();
  } catch (e) { /* 网络抖一下，下个周期再试 */ }
}

function renderProgressPage() {
  S.screen = 'progress';
  const m = S.song.meta;
  app.innerHTML = `${progressTopbar()}
  <main class="progress-wrap">
    <section class="progress-card" aria-labelledby="pg-title">
      <div class="pg-header">
        <div>
          <h1 class="pg-title" id="pg-title">正在分析《${esc(m.title)}》</h1>
          <div class="pg-bar" role="progressbar" aria-labelledby="pg-title" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0"><i id="pg-fill"></i></div>
          <div class="pg-meta"><span id="pg-msg">准备开始…</span><span class="mono" id="pg-elapsed">已用 0 秒</span></div>
        </div>
        <img src="/static/brand/shenzhi-card-progress.webp" width="148" height="148" alt="">
      </div>
      <div class="steps" id="pg-steps">
        ${STEPS.map((s, i) => `<div class="pstep" data-i="${i}"><span class="dot"></span><span class="ps-name">${i + 1}. ${s.label}</span><span class="ps-sub">${s.sub}</span></div>`).join('')}
      </div>
      <div class="pg-note">完成后自动进入播放器。</div>
    </section>
  </main>`;
  $('#btn-back').addEventListener('click', () => { location.hash = '#/'; });
  S.progressBase = -1; S.progressBaseAt = Date.now();
  updateProgressUI();
}

function updateProgressUI() {
  if (S.screen !== 'progress' || !S.song) return;
  const p = S.song.progress || {};
  const stage = p.stage || 'queued';
  const idx = STAGE_INDEX[stage] != null ? STAGE_INDEX[stage] : -1;
  const pct = Math.max(0, Math.min(100, Number(p.percent) || 0));
  const fill = $('#pg-fill');
  if (fill) {
    fill.style.width = pct + '%';
    fill.parentElement.setAttribute('aria-valuenow', Math.round(pct));
  }
  const msg = $('#pg-msg'); if (msg) msg.textContent = `${p.message || '…'}（${pct.toFixed(0)}%）`;
  document.querySelectorAll('#pg-steps .pstep').forEach(el => {
    const i = +el.dataset.i;
    el.classList.toggle('done', idx > i);
    el.classList.toggle('active', idx === i);
  });
  const e = Number(p.elapsed) || 0;
  if (e > S.progressBase) { S.progressBase = e; S.progressBaseAt = Date.now(); }
  const live = Math.max(0, S.progressBase) + (Date.now() - S.progressBaseAt) / 1000;
  const el = $('#pg-elapsed'); if (el) el.textContent = `已用 ${live.toFixed(0)} 秒`;
}

function renderAnalyzeError() {
  S.screen = 'error';
  const m = S.song.meta, p = S.song.progress || {};
  app.innerHTML = `${progressTopbar()}
  <main class="progress-wrap">
    <div class="err-card analysis-error">
      <img class="analysis-error-art" src="/static/brand/shenzhi-card-progress.webp" width="112" height="112" alt="">
      <h2>分析失败：《${esc(m.title)}》</h2>
      <p class="err-text">${esc(p.message || '未知错误')}</p>
      <div class="err-actions">
        <button class="btn" id="btn-retry">重试分析</button>
        <button class="btn ghost" id="btn-log">查看日志</button>
        <a class="btn ghost" href="#/">返回曲库</a>
      </div>
      <pre id="log-box" class="log-box" hidden></pre>
    </div>
  </main>`;
  $('#btn-back').addEventListener('click', () => { location.hash = '#/'; });
  $('#btn-retry').addEventListener('click', async () => {
    try { await api('/api/songs/' + encodeURIComponent(S.songId) + '/reanalyze', { method: 'POST' }); toast('已重新排队'); openSong(S.songId); }
    catch (e) { toast('重试失败：' + e.message, true); }
  });
  $('#btn-log').addEventListener('click', async () => {
    const box = $('#log-box'); if (!box) return;
    box.hidden = false;
    box.textContent = '正在读取日志…';
    try { const r = await fetch('/api/songs/' + encodeURIComponent(S.songId) + '/log'); box.textContent = await r.text(); }
    catch (e) { box.textContent = '读取日志失败：' + e.message; }
  });
}

function renderErrorPage(title, msg) {
  S.screen = 'error';
  app.innerHTML = `${progressTopbar()}
  <main class="progress-wrap">
    <div class="err-card analysis-error">
      <img class="analysis-error-art" src="/static/brand/shenzhi-card-progress.webp" width="112" height="112" alt="">
      <h2>${esc(title)}</h2>
      <p class="err-text">${esc(msg)}</p>
      <div class="err-actions"><a class="btn" href="#/">返回曲库</a></div>
    </div>
  </main>`;
  const b = $('#btn-back'); if (b) b.addEventListener('click', () => { location.hash = '#/'; });
}

/* ============================== 时间 / 小节 / 调性小函数 ============================== */
function dur() { return (S.song && S.song.analysis) ? Number(S.song.analysis.duration) || 0 : 0; }
function currentKey() { return S.overrides.key_locked || (S.song && S.song.analysis ? S.song.analysis.key : 'C major'); }
function barAt(t) {
  const bars = (S.song && S.song.analysis) ? S.song.analysis.bars : [];
  if (!bars.length) return null;
  let lo = 0, hi = bars.length - 1, ans = null;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    const b = bars[mid];
    if (t >= b.start && t < b.end) return b;
    if (t < b.start) hi = mid - 1; else { ans = b; lo = mid + 1; }
  }
  return ans || bars[0];
}
function loopTimes() {
  if (!S.loop.on || S.loop.a == null || S.loop.b == null || !S.song) return { loopStart: 0, loopEnd: 0 };
  const bars = S.song.analysis.bars;
  const a = bars.find(b => b.bar === S.loop.a), b = bars.find(x => x.bar === S.loop.b);
  if (!a || !b || b.end <= a.start) return { loopStart: 0, loopEnd: 0 };
  return { loopStart: a.start, loopEnd: b.end };
}

/* ============================== 播放器：骨架 ============================== */
function enterPlayer() {
  const a = S.song.analysis;
  const ov = S.song.overrides || {};
  S.screen = 'player';
  S.overrides = {
    bars: Object.assign({}, ov.bars || {}),
    bars2: Object.assign({}, ov.bars2 || {}),
    key_locked: ov.key_locked || null,
    capo: ov.capo || 0,
    show_shape: !!ov.show_shape,
    updated_at: ov.updated_at || null,
  };
  S.keyCandidates = S.song.key_candidates || a.key_top3 || [];
  S.effectiveScore = S.song.effective_score != null ? S.song.effective_score : null;
  S.dismissedCandidate = null;
  S.view = 'tab'; S.rate = 1.0; S.semitones = 0; S.playing = false; S.pos = 0;
  S.activeBar = null; S.editingBar = null;
  S.loop = { a: null, b: null, on: false };
  S.masterVol = 0.8;
  S.tracks = {}; TRACK_KEYS.forEach(k => { S.tracks[k] = { vol: 0.85, muted: false, solo: false }; });
  S.drawerOpen = false;
  S.peaks = null; S.waveGeom = null;
  S.waveBars = 8; S.waveWin = null;
  S.playbackRequest++;

  renderPlayerShell();
  bindPlayerEvents();
  setView('tab');
  renderKeyBar();
  renderBanner();
  renderChordGrid();
  setupWaveCanvas();
  drawWave();
  renderTransportValues();
  renderDrawerKey();
  renderDrawerTracks();
  loadPeaks();
  loadMelody();
  initAudioForSong().catch(err => setEngineStatus('error', '播放引擎初始化失败：' + err.message));
}

function renderPlayerShell() {
  const a = S.song.analysis, m = S.song.meta;
  const hasVideo = /^source\.(mp4|webm|mkv)$/i.test(m.source_file || '');
  app.innerHTML = `
  <header class="topbar player-topbar">
    <div class="tb-left">
      <a class="player-brand" href="/" aria-label="DeTap 启动页"><img src="/static/brand/detap-icon.svg" alt="" width="34" height="34"></a>
      <button class="btn ghost" id="btn-back">← 曲库</button>
      <div class="tb-title">
        <div class="song-name">${esc(m.title)}</div>
        <div class="song-sub">${fmtTime(a.duration)} · ${a.n_bars} 小节 · ${a.bpm} BPM · ${a.meter}</div>
      </div>
    </div>
    <div class="tb-right">
      <div class="menu-wrap">
        <button class="btn ghost" id="btn-export">导出…</button>
      </div>
      <button class="btn ghost" id="btn-drawer">混音</button>
      <button class="btn ghost" id="btn-sysinfo" hidden>模型与占用</button>
      ${settingsButton()}
    </div>
  </header>
  <main class="player-wrap">
    <div class="player ${S.drawerOpen ? '' : 'drawer-closed'}" id="player-root">
      <div class="player-main">
        <div class="media-deck" id="media-deck">${hasVideo ? `<figure class="original-preview">
          <video id="original-video" src="/api/media/${encodeURIComponent(S.songId)}/video" muted playsinline preload="metadata" aria-label="原视频"></video>
          <input type="range" id="video-seek" min="0" max="${dur()}" step=".01" value="0" aria-label="视频进度">
          <small id="video-error" hidden>无法在当前浏览器播放此视频，音频仍可使用。</small>
        </figure>` : ''}</div>
        <div class="viewbar">
          <div class="seg-switch" id="view-switch">
            <button type="button" data-view="chord" class="on">和弦 + 波形</button>
            <button type="button" data-view="tab">主音 · 六线谱</button>
          </div>
          <button type="button" class="btn practice-guide" id="open-loop-settings">
            <img src="/static/brand/shenzhi-card-loop.webp" width="62" height="62" alt="">
            <span>设置 A–B 循环</span>
          </button>
          <div class="legend" hidden>
            <span><i class="lg low"></i>黄底＝模型不太确定，建议听了再确认</span>
            <span><i class="lg user"></i>蓝框＝你改过</span>
            <span><i class="lg active"></i>绿框＝正在播放</span>
            <span class="muted">任意小节点一下就能改和弦</span>
          </div>
        </div>
        <div class="keybar" id="keybar"></div>
        <div id="key-banner"></div>
        <div id="chord-view" class="chord-grid"></div>
        <div id="wave-view" class="wave-wrap">
          <div class="wave-toolbar">
            <span class="ctl-label">波形显示</span>
            <div class="seg-switch" id="wave-zoom">
              <button type="button" data-bars="4">4 小节</button>
              <button type="button" data-bars="8" class="on">8 小节</button>
              <button type="button" data-bars="16">16 小节</button>
              <button type="button" data-bars="0">整首</button>
            </div>
            <span id="wave-range" class="muted small"></span>
          </div>
          <canvas id="wave-canvas"></canvas>
        </div>
        <div id="tab-view" class="tab-wrap" hidden>
          <div id="tab-sheet"></div>
          <details id="melody-wrap" class="melody-wrap" hidden>
            <summary>试听与编辑主音</summary>
            <div class="melody-head">
              <b>主音（主旋律）</b>
              <span id="melody-src" class="muted small"></span>
              <span id="melody-edited" class="muted small"></span>
              <button type="button" class="btn-sm" id="melody-reset" hidden>还原全部修改</button>
              <button type="button" class="btn-sm" id="melody-midi">导出 MIDI</button>
              <label class="check"><input type="checkbox" id="melody-show" checked> 显示简谱</label>
            </div>
            <div id="melody-sheet" class="melody-sheet"></div>
          </details>
          <div class="tab-toolbar" hidden>
            <button type="button" class="btn-sm" id="tab-export">导出主音六线谱 SVG</button>
            <span class="muted small">每小节一张卡：上方是和弦名，下面六条线是听写出来的主音（绿色数字＝标在弦上的品位，0＝空弦）；点小节可改和弦。</span>
          </div>
        </div>
        <div id="engine-status" class="engine-status"></div>
      </div>
      <aside class="drawer" id="drawer">
        <div class="drawer-head"><b>播放设定</b><button class="icon-btn" id="drawer-close" title="收起">✕</button></div>
        <div class="drawer-body">
          <section class="dsec">
            <div class="sec-title">总音量</div>
            <div class="row"><input type="range" id="master-vol" min="0" max="1" step="0.01" value="${S.masterVol}"><span class="mono" id="master-vol-val">${Math.round(S.masterVol * 100)}</span></div>
          </section>
          <section class="dsec">
            <div class="sec-title">调性 · 变调夹</div>
            <div class="row key-row"><span class="muted small">当前调性</span><b id="d-curkey"></b><span class="pill auto" id="d-keysrc"></span></div>
            <div class="row">
              <select id="d-key-select"></select>
              <button class="btn-sm" id="d-key-lock">锁定这个调</button>
              <button class="btn-sm ghost" id="d-key-auto">恢复自动</button>
            </div>
            <div class="row">
              <label class="ctl-label" for="d-capo">变调夹</label>
              <select id="d-capo">${[0, 1, 2, 3, 4, 5, 6, 7].map(n => `<option value="${n}">${n === 0 ? '不夹' : n + ' 品'}</option>`).join('')}</select>
              <span class="muted small" id="d-fingering"></span>
            </div>
            <label class="check"><input type="checkbox" id="d-show-shape"> 小节里同时显示指法和弦</label>
          </section>
          <section class="dsec">
            <div class="sec-title">音轨</div>
            <p class="track-solo-help">可同时开启多个 SOLO，只听选中的音轨。</p>
            <div id="d-tracks"></div>
          </section>
        </div>
      </aside>
    </div>
    <div class="transport" id="transport">
      <div class="transport-inner">
        <button id="btn-play" class="btn play-btn" title="播放 / 暂停（空格）">▶ 原曲</button>
        <button type="button" class="btn ghost" id="melody-play">▷ 主音试听</button>
        <div class="time mono"><span id="t-cur">0:00</span><span class="muted"> / </span><span id="t-dur">${fmtTime(a.duration)}</span></div>
        <input id="audio-seek" type="range" min="0" max="${dur()}" step=".01" value="0" aria-label="音频进度">
        <div class="ctl-group">
          <span class="ctl-label">速度</span>
          <input type="range" id="speed" aria-label="播放速度" min="0.2" max="2" step="0.05" value="1">
          <span id="speed-val" class="mono" title="变速不变调（0.2× 到 2×）">1.00×</span>
        </div>
        <details class="transport-more"><summary>移调与循环</summary><div class="transport-options">
        <div class="ctl-group">
          <span class="ctl-label" title="一个半音＝钢琴上相邻两个键的距离">移调（半音）</span>
          <button class="step-btn" id="tr-down" title="降半音（速度不变）">−</button>
          <span id="tr-val" class="mono" title="移调不改速度">0</span>
          <button class="step-btn" id="tr-up" title="升半音（速度不变）">＋</button>
          <button class="step-btn ghost" id="tr-reset" title="回到原调">归零</button>
        </div>
        <div class="ctl-group loop-group">
          <img class="loop-portrait" src="/static/brand/shenzhi-loop.webp" width="30" height="30" alt="">
          <span class="ctl-label">循环</span>
          <button class="btn-sm" id="loop-a" title="把当前正在播放的小节设为 A（起点）">A＝当前小节</button>
          <button class="btn-sm" id="loop-b" title="把当前正在播放的小节设为 B（终点）">B＝当前小节</button>
          <button class="btn-sm ghost" id="loop-clear">清除</button>
          <label class="check"><input type="checkbox" id="loop-on"> 循环播放</label>
          <span id="loop-info" class="muted small"></span>
        </div>
        </div></details>
      </div>
    </div>
  </main>`;
  $('#media-deck').append($('#wave-view'));
}

/* ============================== 导出弹窗（勾选多项 → 确认导出） ============================== */
function exportSafeName(s) { return String(s || 'song').replace(/[\\/:*?"<>|]/g, '_'); }
function triggerUrlDownload(url, name) {
  const a = document.createElement('a');
  a.href = url; if (name) a.download = name; a.style.display = 'none';
  document.body.appendChild(a); a.click(); a.remove();
}
function triggerBlobDownload(blob, name) {
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob); a.download = name; a.style.display = 'none';
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
}
function tabSvgBlobAndName() {
  const Tab = window.GuitarTab; if (!Tab || !S.song || !S.song.analysis) return null;
  const { capo, opts, models } = tabContext();
  const svg = Tab.exportSvg(models, {
    title: `${S.song.meta.title || '六线谱'} · 主音六线谱`,
    capo, melodyByBar: opts.melodyByBar,
  });
  return { svg, name: exportSafeName(S.song.meta.title || 'tab') + '_主音六线谱.svg' };
}
function exportTabSVG() {
  const t = tabSvgBlobAndName(); if (!t) return;
  triggerBlobDownload(new Blob([t.svg], { type: 'image/svg+xml;charset=utf-8' }), t.name);
  toast('主音六线谱 SVG 已导出');
}
function closeExportModal() { const m = $('#export-modal'); if (m) m.remove(); }
function openExportModal() {
  if (!S.songId || !S.song || !S.song.analysis) return;
  closeExportModal();
  const hasMel = !!(S.melody && S.melody.notes && S.melody.notes.length);
  const title = S.song.meta.title || '这首歌';
  const stems = TRACK_KEYS.map(k => `
    <label class="exp-item exp-sub"><input type="checkbox" data-exp="stem:${k}"><span class="exp-name">${TRACK_META[k].cn}</span><span class="exp-desc">${k}.wav</span></label>`).join('');
  const html = `<div class="modal-mask" id="export-modal">
    <div class="modal exp-modal" role="dialog" aria-modal="true" aria-label="导出">
      <h2><span>导出 · ${esc(title)}</span><button type="button" class="icon-btn" data-exp-close title="关闭">✕</button></h2>
      <p class="muted small exp-lead">先勾选要导出的内容（可多选），再点底部「确认导出」。选中的项目会依次下载到浏览器默认下载文件夹。</p>
      <div class="exp-groups">
        <section class="exp-group">
          <div class="exp-gt">谱面与数据</div>
          <label class="exp-item"><input type="checkbox" data-exp="json" checked><span class="exp-name">和弦谱 JSON</span><span class="exp-desc">含改过的和弦 / 调性 / 变调夹</span></label>
          <label class="exp-item"><input type="checkbox" data-exp="tab" ${hasMel ? 'checked' : 'disabled'}><span class="exp-name">主音六线谱 SVG</span><span class="exp-desc">${hasMel ? '当前变调夹 / 指法分配' : '还没有主音数据'}</span></label>
          <label class="exp-item"><input type="checkbox" data-exp="midi" ${hasMel ? 'checked' : 'disabled'}><span class="exp-name">主旋律 MIDI</span><span class="exp-desc">${hasMel ? `${S.melody.n_notes} 个音，含手动修改` : '还没有主音数据'}</span></label>
        </section>
        <section class="exp-group">
          <div class="exp-gt">音频</div>
          <label class="exp-item"><input type="checkbox" data-exp="orig"><span class="exp-name">原曲 WAV</span><span class="exp-desc">original.wav</span></label>
          <label class="exp-item"><input type="checkbox" data-exp="allstems"><span class="exp-name">全部分轨（6 条）</span><span class="exp-desc">一键勾选下面 6 条分轨</span></label>
          <div class="exp-stems">${stems}</div>
        </section>
      </div>
      <div class="exp-foot">
        <button type="button" class="btn-sm ghost" id="exp-check-all">全选</button>
        <button type="button" class="btn-sm ghost" id="exp-check-none">全不选</button>
        <span class="muted small" id="exp-count"></span>
        <span class="exp-sp"></span>
        <button type="button" class="btn ghost" data-exp-close>取消</button>
        <button type="button" class="btn" id="exp-confirm">确认导出</button>
      </div>
    </div>
  </div>`;
  document.body.insertAdjacentHTML('beforeend', html);
  const modal = $('#export-modal');
  // 计数的复选框不含“全部分轨”这个总开关（它只负责一键勾选 6 条分轨）
  const cbs = () => Array.from(modal.querySelectorAll('input[data-exp]')).filter(x => !x.disabled && x.dataset.exp !== 'allstems');
  const sync = () => {
    const stemsCbs = modal.querySelectorAll('input[data-exp^="stem:"]');
    const all = modal.querySelector('input[data-exp="allstems"]');
    const on = Array.from(stemsCbs).filter(x => x.checked).length;
    all.checked = on === stemsCbs.length && on > 0;
    all.indeterminate = on > 0 && on < stemsCbs.length;
    const n = cbs().filter(x => x.checked).length;
    const cnt = $('#exp-count'); if (cnt) cnt.textContent = `已选 ${n} 项`;
    const btn = $('#exp-confirm'); if (btn) btn.disabled = n === 0;
  };
  modal.addEventListener('change', e => {
    const t = e.target;
    if (t.matches('input[data-exp="allstems"]')) {
      modal.querySelectorAll('input[data-exp^="stem:"]').forEach(x => { x.checked = t.checked; });
    }
    sync();
  });
  modal.addEventListener('click', e => {
    if (e.target === modal || e.target.closest('[data-exp-close]')) { closeExportModal(); return; }
    if (e.target.closest('#exp-check-all')) { cbs().forEach(x => { x.checked = true; }); sync(); return; }
    if (e.target.closest('#exp-check-none')) { modal.querySelectorAll('input[data-exp]').forEach(x => { if (!x.disabled) x.checked = false; }); sync(); return; }
  });
  $('#exp-confirm').addEventListener('click', async () => {
    const keys = cbs().filter(x => x.checked).map(x => x.dataset.exp);
    if (!keys.length) return;
    closeExportModal();
    await runExportKeys(keys);
  });
  sync();
  const escKey = ev => { if (ev.key === 'Escape') { closeExportModal(); document.removeEventListener('keydown', escKey); } };
  document.addEventListener('keydown', escKey);
}
async function runExportKeys(keys) {
  const id = encodeURIComponent(S.songId);
  const t = exportSafeName(S.song.meta.title || 'song');
  const total = keys.length;
  toast(`开始导出 ${total} 项（浏览器若询问多文件下载，请点允许）`);
  let n = 0;
  for (const key of keys) {
    try {
      if (key === 'json') triggerUrlDownload(`/api/songs/${id}/export`, t + '_和弦谱.json');
      else if (key === 'tab') { const x = tabSvgBlobAndName(); if (x) triggerBlobDownload(new Blob([x.svg], { type: 'image/svg+xml;charset=utf-8' }), x.name); }
      else if (key === 'midi') triggerUrlDownload(`/api/songs/${id}/melody.mid`, t + '_主旋律.mid');
      else if (key === 'orig') triggerUrlDownload(`/api/media/${id}/original.wav?download=1`, t + '_原曲.wav');
      else if (key.startsWith('stem:')) {
        const k = key.slice(5);
        triggerUrlDownload(`/api/media/${id}/stems/${k}.wav?download=1`, `${t}_分轨_${TRACK_META[k] ? TRACK_META[k].cn : k}.wav`);
      } else continue;
    } catch (e) { console.warn('导出失败', key, e); }
    n++;
    if (n < total) await new Promise(r => setTimeout(r, 350));    // 隔开一点，别让浏览器把连续多个下载当成弹窗拦掉
  }
}

function bindPlayerEvents() {
  for (const id of ['audio-seek', 'video-seek']) {
    const slider = $('#' + id);
    if (slider) slider.addEventListener('input', () => engineSeek(+slider.value, true));
  }
  const video = $('#original-video');
  if (video) {
    video.addEventListener('loadedmetadata', () => syncVideo(true));
    video.addEventListener('error', () => { $('#video-error').hidden = false; });
  }
  $('#btn-back').addEventListener('click', () => { location.hash = '#/'; });
  $('#btn-drawer').addEventListener('click', () => setDrawer(!S.drawerOpen));
  $('#drawer-close').addEventListener('click', () => setDrawer(false));
  $('#btn-sysinfo').addEventListener('click', openSysinfoModal);
  $('#btn-export').addEventListener('click', e => { e.stopPropagation(); openExportModal(); });
  $('#view-switch').addEventListener('click', e => {
    const b = e.target.closest('button[data-view]'); if (!b) return;
    setView(b.dataset.view);
  });
  const tabExp = $('#tab-export');
  if (tabExp) tabExp.addEventListener('click', exportTabSVG);
  // 波形缩放 / 平移按钮
  const wzoom = $('#wave-zoom');
  if (wzoom) wzoom.addEventListener('click', e => {
    const b = e.target.closest('button[data-bars]'); if (!b) return;
    S.waveBars = parseInt(b.dataset.bars, 10);
    wzoom.querySelectorAll('button').forEach(x => x.classList.toggle('on', x === b));
    drawWave();
  });
  const melMidi = $('#melody-midi');
  if (melMidi) melMidi.addEventListener('click', () => { if (S.songId) window.location.href = `/api/songs/${encodeURIComponent(S.songId)}/melody.mid`; });
  const melPlay = $('#melody-play');
  if (melPlay) melPlay.addEventListener('click', toggleMelodyPlay);
  const melReset = $('#melody-reset');
  if (melReset) melReset.addEventListener('click', async () => {
    if (!S.songId || !confirm('把主旋律的所有手动修改都还原成模型结果？')) return;
    try {
      const updated = await api(`/api/songs/${encodeURIComponent(S.songId)}/melody/edit`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ reset: true }) });
      S.melody = updated;
      closeMelodyPicker(); renderMelody(); applyMelodyVisible();
      if (S.view === 'tab') renderTab();
      toast('已还原全部修改');
    } catch (err) { toast('还原失败：' + err.message, true); }
  });
  const melShow = $('#melody-show');
  if (melShow) melShow.addEventListener('change', e => { S.showMelody = e.target.checked; applyMelodyVisible(); });
  $('#btn-play').addEventListener('click', togglePlay);

  $('#speed').addEventListener('input', e => {
    S.rate = parseFloat(e.target.value) || 1;
    const v = $('#speed-val'); if (v) v.textContent = S.rate.toFixed(2) + '×';
    engineUpdateLive();
  });
  $('#tr-down').addEventListener('click', () => changeSemis(-1));
  $('#tr-up').addEventListener('click', () => changeSemis(1));
  $('#tr-reset').addEventListener('click', () => { S.semitones = 0; updateSemisUI(); engineUpdateLive(); });

  $('#loop-a').addEventListener('click', () => setLoopPoint('a'));
  $('#open-loop-settings').addEventListener('click', () => {
    $('#loop-a').closest('details').open = true;
    $('#loop-a').focus();
  });
  $('#loop-b').addEventListener('click', () => setLoopPoint('b'));
  $('#loop-clear').addEventListener('click', () => { S.loop = { a: null, b: null, on: false }; afterLoopChange(); });
  $('#loop-on').addEventListener('change', e => {
    if (e.target.checked && (S.loop.a == null || S.loop.b == null)) {
      e.target.checked = false; toast('先点「A＝当前小节」「B＝当前小节」把起止设好'); return;
    }
    S.loop.on = e.target.checked; afterLoopChange();
  });

  $('#master-vol').addEventListener('input', e => {
    S.masterVol = parseFloat(e.target.value);
    const v = $('#master-vol-val'); if (v) v.textContent = Math.round(S.masterVol * 100);
    applyGains();
  });
  $('#d-key-lock').addEventListener('click', async () => {
    const sel = $('#d-key-select'); if (!sel) return;
    const v = sel.value;
    S.overrides.key_locked = v;
    try {
      await saveOverrides();
      S.dismissedCandidate = null;
      renderKeyBar(); renderBanner(); renderChordGrid(); renderDrawerKey();
      toast('已锁定调性：' + fmtKey(v));
    } catch (e) { toast('保存失败：' + e.message, true); }
  });
  $('#d-key-auto').addEventListener('click', async () => {
    S.overrides.key_locked = null;
    try {
      await saveOverrides();
      S.dismissedCandidate = null;
      renderKeyBar(); renderBanner(); renderChordGrid(); renderDrawerKey();
      toast('已恢复自动识别的调性：' + fmtKey(S.song.analysis.key));
    } catch (e) { toast('保存失败：' + e.message, true); }
  });
  $('#d-capo').addEventListener('change', e => setCapo(parseInt(e.target.value, 10) || 0));
  $('#d-show-shape').addEventListener('change', async e => {
    S.overrides.show_shape = e.target.checked;
    try { await saveOverrides(); renderChordGrid(); renderDrawerKey(); } catch (err) { toast('保存失败：' + err.message, true); }
  });

  // 波形：点一下跳转；左右拖动平移当前窗口；滚轮也能平移（像 AudioJam 只看当前这几小节）
  let waveDrag = null;
  const waveTimeAt = clientX => {
    const cv = $('#wave-canvas'); if (!cv) return null;
    const r = cv.getBoundingClientRect();
    const x = Math.max(0, Math.min(r.width, clientX - r.left));
    const win = S.waveWin || { start: 0, dur: dur() };
    return { t: win.start + (x / r.width) * win.dur, x, width: r.width, win };
  };
  const onDown = e => {
    if (!S.song || !S.song.analysis) return;
    const q = waveTimeAt(e.clientX); if (!q) return;
    if (e.button!==0) return;
    e.currentTarget.setPointerCapture(e.pointerId);
    waveDrag = {x0:e.clientX, t0:q.t, width:q.width, start:q.win.start, dur:q.win.dur};
  };
  const onMove = e => {
    if (!waveDrag) return;
    const dx = e.clientX - waveDrag.x0;
    const r = e.currentTarget.getBoundingClientRect();
    if (Math.abs(dx)<3 && !S.waveDragging) return;
    S.waveDragging = true;
    S.pos = Math.max(0,Math.min(dur(),waveDrag.start+(e.clientX-r.left)/waveDrag.width*waveDrag.dur));
    updatePlayheadUI();
  };
  const onUp = () => {
    if (!waveDrag) return;
    const position = S.waveDragging ? S.pos : waveDrag.t0;
    S.waveDragging = false;
    waveDrag = null;
    engineSeek(position,true);
  };
  const cv = $('#wave-canvas');
  if (cv) {
    cv.addEventListener('pointerdown', onDown);
    cv.addEventListener('pointermove', onMove);
    cv.addEventListener('pointerup', onUp);
    cv.addEventListener('pointercancel', onUp);
  }
  const onResize = () => { if (S.screen === 'player') { setupWaveCanvas(); drawWave(); } };
  window.addEventListener('resize', onResize);
  S.cleanupFns.push(() => {
    window.removeEventListener('mousemove', onMove);
    window.removeEventListener('mouseup', onUp);
    window.removeEventListener('resize', onResize);
  });
}

function setDrawer(open) {
  S.drawerOpen = open;
  const root = $('#player-root'); if (root) root.classList.toggle('drawer-closed', !open);
}

/* ============================== 调性条 / 调性提示 / 改和弦 ============================== */
function renderKeyBar() {
  const el = $('#keybar'); if (!el) return;
  const eff = currentKey();
  const capo = S.overrides.capo || 0;
  const locked = !!S.overrides.key_locked;
  const a = S.song.analysis;
  el.innerHTML = `
    <div class="kb-item"><span class="kb-k">调性</span><b class="kb-v">${fmtKey(eff)}</b><span class="pill ${locked ? 'lock' : 'auto'}">${locked ? '已锁定' : '自动识别'}</span></div>
    <div class="kb-item"><span class="kb-k">BPM</span><b class="kb-v">${a.bpm}</b></div>
    <div class="kb-item"><span class="kb-k">拍号</span><b class="kb-v">${esc(a.meter)}</b><span class="muted small">共 ${a.n_bars} 小节</span></div>
    <div class="kb-item">
      <span class="kb-k">变调夹</span>
      <select id="kb-capo" title="变调夹夹几品">${[0, 1, 2, 3, 4, 5, 6, 7].map(n => `<option value="${n}" ${n === capo ? 'selected' : ''}>${n === 0 ? '不夹' : n + ' 品'}</option>`).join('')}</select>
      ${capo > 0 ? `<span class="muted small">指法调 <b class="kb-fk">${fmtKey(shapeKey(eff, capo))}</b></span>` : '<span class="muted small">按原调指法</span>'}
    </div>`;
  const sel = $('#kb-capo', el);
  if (sel) sel.addEventListener('change', () => setCapo(parseInt(sel.value, 10) || 0));
}

async function setCapo(n) {
  n = Math.max(0, Math.min(7, n));
  S.overrides.capo = n;
  if (n > 0) S.overrides.show_shape = true;   // 夹上变调夹就默认把指法和弦也显示出来
  try {
    await saveOverrides();
    renderKeyBar(); renderChordGrid(); renderDrawerKey();
  } catch (e) { toast('保存失败：' + e.message, true); }
}

function renderBanner() {
  const el = $('#key-banner'); if (!el) return;
  const eff = currentKey();
  const cands = S.keyCandidates || [];
  const top = cands[0];
  if (!top || top[0] === eff || S.dismissedCandidate === top[0]) { el.innerHTML = ''; return; }
  let effScore = S.effectiveScore;
  const hit = cands.find(c => c[0] === eff);
  if (hit) effScore = hit[1];
  if (effScore == null) effScore = 0;
  if (top[1] <= effScore + 1e-9) { el.innerHTML = ''; return; }
  el.innerHTML = `<div class="key-banner">
    <div class="kb-txt">按你改后的和弦重新统计：现在最匹配的调性变成了 <b>${fmtKey(top[0])}</b>（匹配度 ${top[1].toFixed(3)}），当前用的是 <b>${fmtKey(eff)}</b>（${Number(effScore).toFixed(3)}）。<span class="muted">调性决定每个和弦叫几级，切过去后下面的级数会跟着变。</span></div>
    <div class="kb-act">
      <button class="btn-sm" id="kb-adopt">采用 ${fmtKey(top[0])}</button>
      <button class="btn-sm ghost" id="kb-keep">保持 ${fmtKey(eff)}</button>
    </div>
  </div>`;
  $('#kb-adopt', el).addEventListener('click', async () => {
    S.overrides.key_locked = top[0];
    try {
      await saveOverrides();
      S.dismissedCandidate = null;
      renderKeyBar(); renderBanner(); renderChordGrid(); renderDrawerKey();
      toast('调性已切换为 ' + fmtKey(top[0]) + '（已锁定）');
    } catch (e) { toast('保存失败：' + e.message, true); }
  });
  $('#kb-keep', el).addEventListener('click', () => { S.dismissedCandidate = top[0]; renderBanner(); });
}

// 某小节当前生效的和弦（用户改过的优先，其次是模型结果；后半和弦同理）
function effBarChords(b) {
  const key = String(b.bar);
  const edits = S.overrides.bars || {};
  const edits2 = S.overrides.bars2 || {};
  const hasEdit = Object.prototype.hasOwnProperty.call(edits, key);
  const ch = hasEdit ? edits[key] : b.chord;
  const model2 = b.chord2 || '';
  const hasEdit2 = Object.prototype.hasOwnProperty.call(edits2, key);
  const ch2 = hasEdit2 ? (edits2[key] || '') : model2;
  const split = typeof b.split === 'number' ? b.split : 0.5;
  return { key, ch, ch2, split, hasEdit, hasEdit2, hasCh2: !!ch2 };
}

function renderChordGrid() {
  const wrap = $('#chord-view'); if (!wrap || !S.song || !S.song.analysis) return;
  const a = S.song.analysis;
  const effKey = currentKey();
  const capo = S.overrides.capo || 0;
  const showShape = !!S.overrides.show_shape && capo > 0;
  wrap.innerHTML = a.bars.map(b => {
    const ef = effBarChords(b);
    const { key, ch, ch2, hasEdit, hasEdit2, hasCh2 } = ef;
    const low = !hasEdit && b.prob < LOW_CONF;
    const cls = ['cell'];
    if (low) cls.push('low');
    if (hasEdit || hasEdit2) cls.push('user');
    if (S.activeBar === b.bar) cls.push('active');
    if (S.editingBar === b.bar) cls.push('editing');
    if (S.loop.a === b.bar) cls.push('loop-a');
    if (S.loop.b === b.bar) cls.push('loop-b');
    const extra = (b.crema_chord && b.crema_chord !== b.chord ? `；CREMA 原始判断 ${b.crema_chord}` : '') + (b.reason ? `；核验：${b.reason}` : '');
    const extra2 = hasCh2 ? `；小节内换和弦：${b.chord}（前 ${Math.round(ef.split * 100)}%）→ ${b.chord2 || '无'}（后）` : '';
    const tip = `第 ${b.bar} 小节 · ${fmtTime(b.start)}–${fmtTime(b.end)} · 模型给的是 ${b.chord}（${Math.round(b.prob * 100)}%）${extra}${extra2}${low ? ' · 不太确定，建议点开听一下确认' : ''}`;
    const chordHtml = hasCh2
      ? `<div class="chord both"><span class="c1">${esc(ch)}</span><span class="arrow">→</span><span class="c2">${esc(ch2)}</span></div>`
      : `<div class="chord ${ch === 'N' ? 'n' : ''}">${esc(ch)}</div>`;
    const degHtml = hasCh2 ? `${degreeOf(ch, effKey)}→${degreeOf(ch2, effKey)}` : degreeOf(ch, effKey);
    const shapeHtml = showShape ? `指法 ${esc(shapeChord(ch, capo))}${hasCh2 ? ' / ' + esc(shapeChord(ch2, capo)) : ''}` : '';
    return `<div class="${cls.join(' ')}" data-bar="${b.bar}" title="${esc(tip)}">
      <div class="cell-top"><span class="bno">${b.bar}</span>${(hasEdit || hasEdit2) ? '<span class="mark">✎</span>' : (low ? '<span class="mark warn">?</span>' : '')}</div>
      ${chordHtml}
      <div class="degree">${esc(degHtml)}</div>
      ${showShape ? `<div class="shape">${shapeHtml}</div>` : ''}
    </div>`;
  }).join('');
  wrap.querySelectorAll('.cell').forEach(c => c.addEventListener('click', () => openPicker(parseInt(c.dataset.bar, 10))));
  S.activeBar = null;
  const cur = barAt(S.pos);
  if (cur) setActiveBar(cur.bar, false);
  if (S.view === 'tab') renderTab();
}

function setActiveBar(barNo, scroll) {
  if (S.activeBar === barNo && !scroll) return;
  document.querySelectorAll('#chord-view .cell.active').forEach(el => el.classList.remove('active'));
  const el = document.querySelector(`#chord-view .cell[data-bar="${barNo}"]`);
  if (el) {
    el.classList.add('active');
    if (scroll) {
      const wrap = $('#chord-view');
      if (wrap) {
        const er = el.getBoundingClientRect(), wr = wrap.getBoundingClientRect();
        if (er.left < wr.left + 16 || er.right > wr.right - 16) {
          wrap.scrollTo({ left: el.offsetLeft - wrap.clientWidth / 2 + el.offsetWidth / 2, behavior: 'smooth' });
        }
      }
    }
  }
  document.querySelectorAll('#tab-sheet .tab-bar.active').forEach(t => t.classList.remove('active'));
  document.querySelectorAll('#melody-sheet .mel-bar.active').forEach(t => t.classList.remove('active'));
  const tb = document.querySelector(`#tab-sheet .tab-bar[data-bar="${barNo}"]`);
  if (tb) {
    tb.classList.add('active');
    if (scroll && S.view === 'tab') tb.scrollIntoView({ block: 'nearest', inline: 'nearest', behavior: 'smooth' });
  }
  const mb = document.querySelector(`#melody-sheet .mel-bar[data-bar="${barNo}"]`);
  if (mb) mb.classList.add('active');
  S.activeBar = barNo;
}

/* ============================== 主旋律（简谱行） ============================== */
function loadMelody() {
  stopMelodyPlay();
  S.melody = null; S.melCurNote = null;
  const wrap = $('#melody-wrap'); if (wrap) wrap.hidden = true;
  const sheet = $('#melody-sheet'); if (sheet) sheet.innerHTML = '';
  if (!S.songId) return;
  const sid = S.songId;
  api('/api/songs/' + encodeURIComponent(sid) + '/melody').then(m => {
    if (S.songId !== sid) return;
    S.melody = m;
    renderMelody();
    applyMelodyVisible();
    if (S.view === 'tab') renderTab();
  }).catch(() => { /* 主旋律没有也不影响别的功能 */ });
}

function applyMelodyVisible() {
  const wrap = $('#melody-wrap'); if (!wrap) return;
  const has = !!(S.melody && S.melody.notes && S.melody.notes.length);
  wrap.hidden = !has || !S.showMelody || S.view !== 'tab';
}

function renderMelody() {
  const sheet = $('#melody-sheet'); if (!sheet) return;
  const m = S.melody;
  if (!m || !m.notes || !m.notes.length) { sheet.innerHTML = ''; return; }
  const srcEl = $('#melody-src');
  if (srcEl) {
    srcEl.textContent = `${m.source_label || m.source} · ${m.n_notes} 个音符 · 调 ${m.key || '—'}（简谱 1=${m.jianpu_1 || 'C'}）· 十六分网格量化 · 点音符可改`;
  }
  const edEl = $('#melody-edited'), resetBtn = $('#melody-reset');
  const nops = m.n_ops || 0;
  if (edEl) edEl.textContent = nops ? `已手动修改 ${nops} 处` : '';
  if (resetBtn) resetBtn.hidden = !nops;
  const byBar = {};
  for (const n of m.notes) (byBar[n.bar] = byBar[n.bar] || []).push(n);
  const bars = (S.song.analysis.bars || []).map(b => b.bar);
  sheet.innerHTML = bars.map(bn => {
    const ns = byBar[bn] || [];
    const html = ns.map(n => {
      const dots = Math.min(2, Math.abs(n.octave || 0));
      const hi = n.octave > 0 ? `<span class="oct">${'·'.repeat(dots)}</span>` : '';
      const lo = n.octave < 0 ? `<span class="oct">${'·'.repeat(dots)}</span>` : '';
      const dg = String(n.deg || '');
      const degHtml = dg.startsWith('#') ? `<span class="acc">#</span>${esc(dg.slice(1))}` : esc(dg);
      const cls = (n.qdur <= 0.25 ? 'sixteenth' : (n.qdur <= 0.5 ? 'eighth' : '')) + (n.edited ? ' edited' : '');
      const hold = n.qdur >= 1.75 ? `<span class="hold">${'–'.repeat(Math.min(3, Math.round(n.qdur) - 1))}</span>` : '';
      const ttl = (n.edited ? '（手动改过）' : '') + `${n.name} · ${n.dur}s · 第 ${n.bar} 小节第 ${(n.beat + 1).toFixed(2)} 拍 · 点击可改音高/删除`;
      return `<span class="mel-note ${cls}" data-s="${n.start}" data-oi="${n.oi}" title="${esc(ttl)}"><span class="core">${hi}<span class="num">${degHtml}</span>${lo}${hold}</span></span>`;
    }).join('');
    return `<div class="mel-bar" data-bar="${bn}" title="第 ${bn} 小节 · 点一下改和弦"><span class="mel-bno">${bn}</span><span class="mel-notes">${html || '<span class="muted">·</span>'}</span></div>`;
  }).join('');
  sheet.querySelectorAll('.mel-bar').forEach(el => el.addEventListener('click', () => openPicker(parseInt(el.dataset.bar, 10))));
  sheet.querySelectorAll('.mel-note').forEach(el => el.addEventListener('click', e => {
    e.stopPropagation();
    const oi = parseInt(el.dataset.oi, 10);
    const n = m.notes.find(x => x.oi === oi);
    if (!isNaN(oi) && n) openMelodyPicker(oi, n, el);
  }));
}

function closeMelodyPicker() {
  const p = $('#mel-pop'); if (p) p.remove();
  if (S.melOutside) { document.removeEventListener('mousedown', S.melOutside); S.melOutside = null; }
  S.melEditing = null;
}

function openMelodyPicker(oi, n, anchorEl) {
  closeMelodyPicker();
  S.melEditing = oi;
  const pop = document.createElement('div');
  pop.id = 'mel-pop'; pop.className = 'mel-pop';
  pop.innerHTML = `<div class="mel-pop-head">第 ${n.bar} 小节 · ${esc(n.name)}（MIDI ${n.midi}）· 简谱 ${esc(n.deg)}${n.octave > 0 ? '（高八度）' : (n.octave < 0 ? '（低八度）' : '')}${n.edited ? ' · 已手动改' : ''}</div>
    <div class="mel-pop-row">
      <button type="button" data-act="play">试听这个音</button>
      <button type="button" data-act="down">降半音 (−1)</button>
      <button type="button" data-act="up">升半音 (+1)</button>
      <button type="button" data-act="del" class="danger">删掉这个音</button>
      ${n.edited || n.tech_manual ? '<button type="button" data-act="clear">还原这个音</button>' : ''}
      <button type="button" data-act="close">关闭</button>
    </div>
    <div class="mel-pop-row"><label>技法 <select id="note-tech">
      <option value="">无标记</option>
      ${Object.entries(window.GuitarTab.TECH_LABELS).map(([id,label])=>`<option value="${id}" ${n.tech===id?'selected':''}>${label}</option>`).join('')}
      </select></label><button type="button" data-act="tech">保存技法</button></div>`;
  document.body.appendChild(pop);
  const r = anchorEl.getBoundingClientRect(), pr = pop.getBoundingClientRect();
  const left = Math.min(window.innerWidth - pr.width - 8, Math.max(8, r.left + r.width / 2 - pr.width / 2));
  let top = r.bottom + 6;
  if (top + pr.height > window.innerHeight - 8) top = Math.max(8, r.top - pr.height - 6);
  pop.style.left = left + 'px'; pop.style.top = top + 'px';
  pop.addEventListener('click', async e => {
    const b = e.target.closest('button[data-act]'); if (!b) return;
    const act = b.dataset.act;
    if (act === 'close') { closeMelodyPicker(); return; }
    if (act === 'play') { playSingleMelodyNote(n); return; }
    const body = act === 'del' ? { i: oi, del: true }
      : act === 'clear' ? { i: oi, clear: true }
      : act === 'tech' ? { i: oi, tech: pop.querySelector('#note-tech').value }
      : { i: oi, midi: n.midi + (act === 'up' ? 1 : -1) };
    try {
      const updated = await api(`/api/songs/${encodeURIComponent(S.songId)}/melody/edit`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
      });
      S.melody = updated;
      closeMelodyPicker();
      renderMelody(); applyMelodyVisible();
      if (S.view === 'tab') renderTab();
      toast(act === 'del' ? '已删掉这个音' : act === 'clear' ? '已还原这个音' : act === 'tech' ? '技法已保存' : '音高已修改并保存');
    } catch (err) { toast('保存失败：' + err.message, true); }
  });
  S.melOutside = ev => {
    if (!pop.contains(ev.target) && !anchorEl.contains(ev.target)) closeMelodyPicker();
  };
  setTimeout(() => document.addEventListener('mousedown', S.melOutside), 0);
}

function updateMelodyPos(posArg) {
  const m = S.melody;
  if (!m || !m.notes || !m.notes.length) return;
  if (S.melSynth && typeof posArg !== 'number') return;   // 试听主音模式由合成器时间轴控制高亮
  const now = typeof posArg === 'number' ? posArg : S.pos;
  const sheet = $('#melody-sheet');
  if (!sheet || sheet.offsetParent === null) return;
  let cur = null;
  for (const n of m.notes) {
    if (n.start > now) break;
    if (n.start <= now && now < n.end) { cur = n; break; }
  }
  const key = cur ? cur.start : null;
  if (key === S.melCurNote) return;
  S.melCurNote = key;
  sheet.querySelectorAll('.mel-note.on').forEach(el => el.classList.remove('on'));
  if (cur) {
    const el = sheet.querySelector(`.mel-note[data-s="${cur.start}"]`);
    if (el) el.classList.add('on');
  }
}

/* ============================== 主音试听（WebAudio 合成） ============================== */
function melAudioCtx() {
  const AC = window.AudioContext || window.webkitAudioContext;
  if (!AC) { toast('浏览器不支持音频合成', true); return null; }
  return S.previewCtx ||= new AC();
}
function synthMelNote(ctx, midi, when, dur, vol) {
  const osc = ctx.createOscillator(), g = ctx.createGain();
  osc.type = 'triangle';
  osc.frequency.value = 440 * Math.pow(2, (midi - 69) / 12);
  const v = vol || 0.24;
  const d = Math.max(0.08, dur);
  g.gain.setValueAtTime(0.0001, when);
  g.gain.exponentialRampToValueAtTime(v, when + 0.012);
  g.gain.setValueAtTime(v, Math.max(when + 0.02, when + d - 0.03));
  g.gain.exponentialRampToValueAtTime(0.0001, when + d + 0.05);
  osc.connect(g); g.connect(ctx.destination);
  osc.start(when); osc.stop(when + d + 0.08);
  return osc;
}
async function playSingleMelodyNote(n) {
  const ctx = melAudioCtx(); if (!ctx) return;
  const request = ++S.playbackRequest;
  enginePause();
  stopMelodyPlay();
  try { await ctx.resume(); } catch { toast('无法启动试听音频',true); return; }
  if (request!==S.playbackRequest) return;
  const d = Math.max(0.35, Math.min(1.5, (n.end - n.start) || 0.4));
  S.singleNote = synthMelNote(ctx, n.midi, ctx.currentTime + 0.03, d, 0.3);
}
function stopMelodyPlay() {
  if (S.singleNote) { try { S.singleNote.stop(); } catch {} S.singleNote=null; }
  S.previewStarting = false;
  if (S.melSynth) {
    try { S.melSynth.nodes.forEach(o => { try { o.stop(); } catch (e) {} }); } catch (e) {}
    S.melSynth = null;
  }
  if (S.melRaf) { cancelAnimationFrame(S.melRaf); S.melRaf = null; }
  const btn = $('#melody-play'); if (btn) {btn.textContent = '▷ 主音试听'; btn.setAttribute('aria-pressed','false');}
  document.querySelectorAll('#melody-sheet .mel-note.on').forEach(el => el.classList.remove('on'));
  S.melCurNote = null;
  syncVideo();
}
async function startMelodyPlay(position) {
  if (!S.melody || !S.melody.notes || !S.melody.notes.length) { toast('还没有主旋律可试听', true); return; }
  const ctx = melAudioCtx(); if (!ctx) return;
  const request=++S.playbackRequest;
  enginePause();
  stopMelodyPlay();
  S.previewStarting=true;
  let pos=position ?? S.pos;
  if (pos>=S.melody.notes.at(-1).end-.02) pos=0;
  try { await ctx.resume(); } catch {
    if(request===S.playbackRequest){stopMelodyPlay();toast('无法启动试听音频',true);}
    return;
  }
  if(request!==S.playbackRequest) return;
  S.previewStarting=false;
  const t0 = ctx.currentTime + 0.025;
  const nodes = [];
  let lastEnd = pos;
  const rate = S.rate;
  S.melody.notes.forEach(n => {
    if (n.end <= pos + 0.01) return;
    const s = Math.max(n.start, pos);
    const d = Math.max(0.06, Math.min(2.4, (n.end - s)/rate));
    nodes.push(synthMelNote(ctx, n.midi+S.semitones, t0 + (s - pos)/rate, d, 0.3));
    lastEnd = Math.max(lastEnd, n.end);
  });
  S.melSynth = { ctx, nodes, startPos: pos, startTime: t0, endPos: lastEnd };
  const btn = $('#melody-play'); if (btn) {btn.textContent = '■ 主音试听'; btn.setAttribute('aria-pressed','true');}
  const tick = () => {
    const ms = S.melSynth; if (!ms) return;
    const cur = ms.startPos + Math.max(0, ms.ctx.currentTime - ms.startTime)*rate;
    if (!S.waveDragging) {
      S.pos = Math.min(dur(),cur);
      updatePlayheadUI();
      updateMelodyPos(cur);
      if (cur >= ms.endPos + 0.15) { stopMelodyPlay(); return; }
    }
    S.melRaf = requestAnimationFrame(tick);
  };
  S.melRaf = requestAnimationFrame(tick);
}
function toggleMelodyPlay() {
  if (S.melSynth || S.previewStarting) {S.playbackRequest++;stopMelodyPlay();}
  else startMelodyPlay();
}

/* ============================== 六线谱（和弦指法图版） ============================== */
function tabContext() {
  const Tab = window.GuitarTab;
  const a = S.song.analysis;
  const capo = S.overrides.capo || 0;
  const opts = { bpm: a.bpm || 100, capo, pattern: S.tabPattern || 'arp5321' };
  const bars = a.bars.map(b => {
    const ef = effBarChords(b);
    return { bar: b.bar, start: b.start, end: b.end, chord: ef.ch, chord2: ef.ch2, split: ef.split };
  });
  const models = Tab.buildBars(bars, opts);
  // 主音分配到弦/品（动态规划），画在六线谱上
  let mel = null;
  if (S.melody && S.melody.notes && S.melody.notes.length) mel = Tab.assignMelody(S.melody.notes, { capo });
  opts.melodyByBar = mel ? mel.byBar : null;
  return { Tab, capo, opts, models, mel };
}

function renderTab() {
  const sheet = $('#tab-sheet'); if (!sheet || !S.song || !S.song.analysis) return;
  if (!window.GuitarTab) { sheet.innerHTML = '<div class="muted">六线谱模块没加载</div>'; return; }
  const { Tab, capo, models, mel } = tabContext();
  const a = S.song.analysis, m = S.song.meta;
  const info = mel
    ? `主音 ${mel.assigned} 个音已分配到弦/品${mel.skipped ? `（${mel.skipped} 个超出音域未画）` : ''}`
    : '这首歌还没有主音数据（只显示和弦名）';
  const capoNote = capo > 0 ? ` · 变调夹 ${capo} 品（品位按指法调写，0＝夹住后的空弦）` : '';
  sheet.setAttribute('aria-label', info + capoNote);
  sheet.innerHTML = models.map((mm,index) => `<div class="tab-bar ${mm.bar === S.activeBar ? 'active' : ''}" data-bar="${mm.bar}"><button type="button" class="tab-edit" aria-label="编辑第 ${mm.bar} 小节和弦">编辑</button><svg viewBox="0 0 ${Tab.W} ${Tab.H}" xmlns="http://www.w3.org/2000/svg">${Tab.barInner(mm, { capo, melodyByBar: mel ? mel.byBar : null, continuous:true, first:index===0, themed:true })}<line class="tab-playhead" x1="50" x2="50" y1="39" y2="153"/></svg></div>`).join('');
  sheet.querySelectorAll('.tab-bar').forEach(el => {
    const barNo = +el.dataset.bar;
    el.querySelector('button').addEventListener('click', () => openPicker(barNo));
    const svg = el.querySelector('svg');
    let pressX;
    svg.addEventListener('pointerdown', e => { pressX = e.clientX; });
    svg.addEventListener('click', e => {
      if (pressX != null && Math.abs(e.clientX-pressX)>8) return;
      const target = e.target.closest('.tab-note[data-oi]');
      if (target?.dataset.oi && S.melody) {
        const note = S.melody.notes.find(item=>item.oi===Number(target.dataset.oi));
        if (note) { openMelodyPicker(note.oi,note,target); return; }
      }
      const bar = a.bars.find(b => b.bar===barNo);
      const rect = svg.getBoundingClientRect();
      const fraction = Math.max(0, Math.min(1, ((e.clientX-rect.left)*Tab.W/rect.width-50)/(Tab.W-70)));
      if (bar) engineSeek(bar.start + fraction*(bar.end-bar.start), true);
    });
  });
  updateTabPlayhead(barAt(S.pos));
}

async function saveOverrides() {
  const payload = {
    bars: S.overrides.bars,
    bars2: S.overrides.bars2 || {},
    key_locked: S.overrides.key_locked,
    capo: S.overrides.capo,
    show_shape: S.overrides.show_shape,
  };
  const resp = await api('/api/songs/' + encodeURIComponent(S.songId) + '/overrides', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
  });
  const o = resp.overrides;
  S.overrides.bars = o.bars || {};
  S.overrides.bars2 = o.bars2 || {};
  S.overrides.key_locked = o.key_locked || null;
  S.overrides.capo = o.capo || 0;
  S.overrides.show_shape = !!o.show_shape;
  S.overrides.updated_at = o.updated_at || null;
  S.keyCandidates = resp.key_candidates || [];
  S.effectiveScore = resp.effective_score;
  return resp;
}

async function setBarChord(barNo, chord) {
  const model = S.song.analysis.bars.find(b => b.bar === barNo);
  if (!model) return;
  const key = String(barNo);
  const prev = S.overrides.bars[key];
  const hadPrev = Object.prototype.hasOwnProperty.call(S.overrides.bars, key);
  if (chord === model.chord) delete S.overrides.bars[key];
  else S.overrides.bars[key] = chord;
  try {
    await saveOverrides();
    renderKeyBar(); renderBanner(); renderChordGrid();
    toast(`第 ${barNo} 小节 → ${chord}（已保存）`);
  } catch (e) {
    if (hadPrev) S.overrides.bars[key] = prev; else delete S.overrides.bars[key];
    renderChordGrid();
    toast('保存失败：' + e.message, true);
  }
}

async function setBarChord2(barNo, chord) {
  const model = S.song.analysis.bars.find(b => b.bar === barNo);
  if (!model) return;
  const key = String(barNo);
  const model2 = model.chord2 || '';
  const prev = S.overrides.bars2[key];
  const hadPrev = Object.prototype.hasOwnProperty.call(S.overrides.bars2, key);
  // chord 为空串表示「取消后半和弦」（模型本来有的话要显式记一笔空串，覆盖模型结果）
  if (chord === model2) delete S.overrides.bars2[key];
  else S.overrides.bars2[key] = chord;
  try {
    await saveOverrides();
    renderKeyBar(); renderBanner(); renderChordGrid();
    toast(chord ? `第 ${barNo} 小节后半 → ${chord}（已保存）` : `第 ${barNo} 小节已取消后半和弦（已保存）`);
  } catch (e) {
    if (hadPrev) S.overrides.bars2[key] = prev; else delete S.overrides.bars2[key];
    renderChordGrid();
    toast('保存失败：' + e.message, true);
  }
}

function closePicker() {
  const el = $('#chord-picker'); if (el) el.remove();
  S.editingBar = null;
  document.querySelectorAll('#chord-view .cell.editing, #tab-sheet .tab-bar.editing').forEach(c => c.classList.remove('editing'));
}

// 当前视图里某小节的可定位元素（和弦谱格子 或 六线谱小节）
function barAnchor(barNo) {
  const sel = S.view === 'tab' ? '#tab-sheet .tab-bar' : '#chord-view .cell';
  return document.querySelector(`${sel}[data-bar="${barNo}"]`);
}

function positionPicker(picker, cell) {
  if (!cell) return;
  const r = cell.getBoundingClientRect();
  const pw = picker.offsetWidth || 318, ph = picker.offsetHeight || 220;
  let left = Math.min(Math.max(8, r.left + r.width / 2 - pw / 2), window.innerWidth - pw - 8);
  let top = r.bottom + 10;
  if (top + ph > window.innerHeight - 100) top = Math.max(8, r.top - ph - 10);
  picker.style.left = left + 'px';
  picker.style.top = top + 'px';
}

function chordReviewCandidate(spans,start,end) {
  const weights=new Map();
  for(const item of spans){
    const overlap=Math.min(end,item.end)-Math.max(start,item.start);
    if(overlap>0) weights.set(item.chord,(weights.get(item.chord)||0)+overlap);
  }
  const best=[...weights].sort((a,b)=>b[1]-a[1])[0];
  return best && best[1]>=(end-start)*.55 ? best[0] : null;
}

function openPicker(barNo) {
  closePicker();
  const a = S.song.analysis;
  const model = a.bars.find(b => b.bar === barNo);
  if (!model) return;
  S.editingBar = barNo;
  const cell0 = barAnchor(barNo);
  if (cell0) cell0.classList.add('editing');

  const init = effBarChords(model);
  let part = 'a';                                   // 'a' = 整小节/前半；'b' = 后半（小节内换和弦）
  let { root, suffix: suf } = splitChord(init.ch);  // suf 为 null 表示 N（无和弦）
  let sp2 = init.ch2 ? splitChord(init.ch2) : { root: null, suffix: '' };
  let r2 = sp2.root, suf2 = sp2.suffix === null ? '' : sp2.suffix;

  const picker = document.createElement('div');
  picker.className = 'picker'; picker.id = 'chord-picker';
  const reviewSong = S.songId;
  let review = S.chordReview?.songId===reviewSong ? S.chordReview.spans : null;
  let reviewing = false, reviewError = '';

  const draw = () => {
    const ef = effBarChords(model);
    const hasSecond = ef.hasCh2;
    if (part === 'b' && !hasSecond) part = 'a';
    const p = part === 'b' ? { root: r2, suf: suf2, isN: false } : { root, suf, isN: suf === null };
    const top3 = (model.top3 || []).map(([c, v]) => `${esc(c)} ${Math.round(v * 100)}%`).join(' · ');
    const splitPct = Math.round(ef.split * 100);
    const splitTime = model.start+(model.end-model.start)*ef.split;
    const from = part==='b' ? splitTime : model.start;
    const to = part==='a' && hasSecond ? splitTime : model.end;
    const candidate = review ? chordReviewCandidate(review,from,to) : null;
    const currentChord = part==='b' ? ef.ch2 : ef.ch;
    const modelSplitInfo = model.chord2 ? ` · 检测到小节内换和弦：${esc(model.chord)}（前 ${Math.round((model.split || 0.5) * 100)}%）→ ${esc(model.chord2)}（后）` : '';
    picker.innerHTML = `
      <div class="picker-head">
        <div><b>第 ${barNo} 小节</b> <span class="muted small">${fmtTime(model.start)} – ${fmtTime(model.end)}</span></div>
        <button type="button" class="icon-btn" data-act="close" title="关闭（Esc）">✕</button>
      </div>
      <div class="picker-sub muted small">模型判断：${top3 || '—'}${model.reason ? ` · <span class="pill auto">${esc(model.reason)}</span>` : ''}${modelSplitInfo}${(ef.hasEdit || ef.hasEdit2) ? ' · <span class="pill user">你已改过</span>' : ''}</div>
      <div class="picker-review">
        ${review ? (candidate ? `<span>原声复核 · <b>${esc(candidate)}</b></span>` : '<span>原声复核 · 这段没有稳定候选</span>')
          : `<button type="button" class="btn-sm" data-review="start" ${reviewing?'disabled':''}>${reviewing?'正在听原声…':'复核和弦'}</button>`}
        ${candidate ? '<button type="button" class="btn-sm" data-review="listen">听这段</button>' : ''}
        ${candidate && candidate!==currentChord ? '<button type="button" class="btn-sm" data-review="apply">采用备选</button>' : ''}
        ${reviewError ? `<small class="muted">${esc(reviewError)}</small>` : ''}
      </div>
      <div class="part-tabs">
        <button type="button" data-part="a" class="${part === 'a' ? 'sel' : ''}">${hasSecond ? `前半（${splitPct}%）：${esc(ef.ch)}` : `整小节：${esc(ef.ch)}`}</button>
        <button type="button" data-part="b" class="${part === 'b' ? 'sel' : ''}">${hasSecond ? `后半：${esc(ef.ch2)}` : '＋ 后半加和弦'}</button>
      </div>
      <div class="roots">${NOTE.map(n => `<button type="button" class="root-btn ${p.root === n && !p.isN ? 'sel' : ''}" data-root="${n}">${n}</button>`).join('')}</div>
      <div class="quals">
        ${CHORD_QUALITIES.map(q => `<button type="button" data-q="${q.key}" class="${p.suf === q.suffix && !p.isN ? 'sel' : ''}">${q.label}</button>`).join('')}
        ${part === 'b'
          ? `<button type="button" data-q="clear" class="wide">取消后半和弦（恢复整小节一个和弦）</button>`
          : `<button type="button" data-q="N" class="wide ${p.isN ? 'sel' : ''}">N（无和弦）</button>`}
      </div>
      <div class="picker-foot">
        <span class="small muted">点选即生效并自动保存</span>
        <button type="button" class="btn-sm ghost" data-act="reset" ${(ef.hasEdit || ef.hasEdit2) ? '' : 'disabled'}>还原为模型结果</button>
      </div>`;
    picker.querySelector('[data-review="start"]')?.addEventListener('click',async ()=>{
      reviewing=true;reviewError='';draw();
      try{
        const result=await api(`/api/songs/${encodeURIComponent(reviewSong)}/chord-review`,{method:'POST'});
        review=result.spans;
        if (S.songId===reviewSong) S.chordReview={songId:reviewSong,spans:review};
      }catch(error){reviewError=error.message;}
      finally{
        reviewing=false;
        if(picker.isConnected){draw();positionPicker(picker,barAnchor(barNo));}
      }
    });
    picker.querySelector('[data-review="listen"]')?.addEventListener('click',()=>{
      const originalPlaying=S.playing;
      engineSeek(from,true);
      if(!originalPlaying) togglePlay();
    });
    picker.querySelector('[data-review="apply"]')?.addEventListener('click',()=>{
      if(part==='b') ({root:r2,suffix:suf2}=splitChord(candidate));
      else ({root,suffix:suf}=splitChord(candidate));
      apply();
    });
    picker.querySelectorAll('[data-part]').forEach(btn => btn.addEventListener('click', async () => {
      const want = btn.dataset.part;
      if (want === 'b') {
        const cur = effBarChords(model);
        if (!cur.hasCh2) {
          // 模型没检测到小节内换和弦：先把后半默认成和前半一样，再由用户点选改成别的和弦
          const def = cur.ch === 'N' ? '' : cur.ch;
          if (!def) return;
          await setBarChord2(barNo, def);
          const t = splitChord(def);
          r2 = t.root; suf2 = t.suffix === null ? '' : t.suffix;
        } else {
          const t = splitChord(cur.ch2);
          r2 = t.root; suf2 = t.suffix === null ? '' : t.suffix;
        }
        part = 'b';
      } else {
        part = 'a';
      }
      draw(); positionPicker(picker, barAnchor(barNo));
      const c = barAnchor(barNo); if (c) { c.classList.add('editing'); ensureCellVisible(c); }
    }));
    picker.querySelectorAll('[data-root]').forEach(btn => btn.addEventListener('click', () => {
      if (part === 'b') { r2 = btn.dataset.root; apply(); return; }
      root = btn.dataset.root;
      if (suf === null) suf = '';
      apply();
    }));
    picker.querySelectorAll('[data-q]').forEach(btn => btn.addEventListener('click', async () => {
      const k = btn.dataset.q;
      if (k === 'clear') {
        await setBarChord2(barNo, '');
        part = 'a'; r2 = null; suf2 = '';
        draw(); positionPicker(picker, barAnchor(barNo));
        const c = barAnchor(barNo); if (c) { c.classList.add('editing'); ensureCellVisible(c); }
        return;
      }
      if (part === 'b') { suf2 = (CHORD_QUALITIES.find(q => q.key === k) || { suffix: '' }).suffix; apply(); return; }
      if (k === 'N') { suf = null; apply(); return; }
      suf = (CHORD_QUALITIES.find(q => q.key === k) || { suffix: '' }).suffix;
      if (root) apply();
      else draw();
    }));
    picker.querySelector('[data-act="close"]').addEventListener('click', closePicker);
    picker.querySelector('[data-act="reset"]').addEventListener('click', async () => {
      delete S.overrides.bars[String(barNo)];
      delete S.overrides.bars2[String(barNo)];
      try {
        await saveOverrides();
        renderKeyBar(); renderBanner(); renderChordGrid();
        const m = model.chord;
        ({ root, suffix: suf } = splitChord(m));
        part = 'a';
        const t = model.chord2 ? splitChord(model.chord2) : { root: null, suffix: '' };
        r2 = t.root; suf2 = t.suffix === null ? '' : t.suffix;
        draw(); positionPicker(picker, barAnchor(barNo));
        const c = barAnchor(barNo); if (c) c.classList.add('editing');
        toast(`第 ${barNo} 小节已还原为模型结果（${m}${model.chord2 ? ' → ' + model.chord2 : ''}）`);
      } catch (e) { toast('保存失败：' + e.message, true); }
    });
  };

  const apply = async () => {
    if (part === 'b') {
      const ch = r2 + (suf2 || '');
      await setBarChord2(barNo, ch);
    } else {
      const ch = suf === null ? 'N' : (root + suf);
      await setBarChord(barNo, ch);
    }
    draw();
    positionPicker(picker, barAnchor(barNo));
    const c = barAnchor(barNo); if (c) { c.classList.add('editing'); ensureCellVisible(c); }
  };

  draw();
  document.body.appendChild(picker);
  positionPicker(picker, cell0);
}

function ensureCellVisible(cell) {
  if (!cell) return;
  if (cell.closest('#tab-sheet')) { cell.scrollIntoView({ block: 'nearest', behavior: 'smooth' }); return; }
  const wrap = $('#chord-view'); if (!wrap) return;
  const er = cell.getBoundingClientRect(), wr = wrap.getBoundingClientRect();
  if (er.left < wr.left + 16 || er.right > wr.right - 16) {
    wrap.scrollTo({ left: cell.offsetLeft - wrap.clientWidth / 2 + cell.offsetWidth / 2, behavior: 'smooth' });
  }
}

/* ============================== 变调夹 / 调性抽屉 ============================== */
function renderDrawerKey() {
  if (S.screen !== 'player') return;
  const eff = currentKey();
  const sel = $('#d-key-select');
  if (sel) {
    const opts = [];
    for (const mode of ['major', 'minor']) for (const n of NOTE) {
      const v = `${n} ${mode}`;
      opts.push(`<option value="${v}" ${v === eff ? 'selected' : ''}>${fmtKey(v)}</option>`);
    }
    sel.innerHTML = opts.join('');
  }
  const ck = $('#d-curkey'); if (ck) ck.textContent = fmtKey(eff);
  const src = $('#d-keysrc');
  if (src) { src.textContent = S.overrides.key_locked ? '用户锁定' : '自动识别'; src.className = 'pill ' + (S.overrides.key_locked ? 'lock' : 'auto'); }
  const capo = S.overrides.capo || 0;
  const cs = $('#d-capo'); if (cs) cs.value = String(capo);
  const fk = $('#d-fingering');
  if (fk) fk.textContent = capo > 0 ? `按 ${fmtKey(shapeKey(eff, capo))} 指法弹` : '不夹变调夹（原调指法）';
  const chk = $('#d-show-shape');
  if (chk) { chk.checked = !!S.overrides.show_shape; chk.disabled = capo === 0; }
}

function renderDrawerTracks() {
  const box = $('#d-tracks'); if (!box) return;
  const anySolo = TRACK_KEYS.some(k => S.tracks[k].solo);
  box.innerHTML = TRACK_KEYS.map(k => {
    const t = S.tracks[k], meta = TRACK_META[k];
    // 有效静音：自己点了静音，或别的轨正在独奏（被自动压掉）→ 按钮亮白显示出来
    const muteCls = 'tbtn mute' + (t.muted ? ' on' : '') + ((anySolo && !t.solo) ? ' eff' : '');
    const muteTip = t.muted ? '已静音：点一下取消' : ((anySolo && !t.solo) ? '别的轨正在独奏，这一轨被自动静音' : '静音：这条轨不发声');
    return `<div class="track-row" data-track="${k}">
      <span class="dot" style="background:${meta.color}"></span>
      <span class="track-name">${meta.cn}</span>
      <button type="button" class="${muteCls}" data-act="mute" title="${muteTip}">MUTE</button>
      <button type="button" class="tbtn solo ${t.solo ? 'on' : ''}" data-act="solo" aria-label="${meta.cn} SOLO" aria-pressed="${t.solo}" title="切换此轨的 SOLO，可与其他轨同时开启">SOLO</button>
      <input type="range" min="0" max="1" step="0.01" value="${t.vol}" data-act="vol" title="这条轨的音量">
    </div>`;
  }).join('');
  box.querySelectorAll('.track-row').forEach(row => {
    const k = row.dataset.track;
    row.querySelector('[data-act="mute"]').addEventListener('click', () => {
      const t = S.tracks[k];
      t.muted = !t.muted;
      if (t.muted) t.solo = false;          // 静音和独奏互斥
      renderDrawerTracks(); applyGains();
    });
    row.querySelector('[data-act="solo"]').addEventListener('click', () => {
      const t = S.tracks[k];
      t.solo = !t.solo;
      if (t.solo) t.muted = false;
      renderDrawerTracks(); applyGains();
      box.querySelector(`[data-track="${k}"] [data-act="solo"]`).focus({preventScroll:true});
    });
    const vol = row.querySelector('[data-act="vol"]');
    vol.addEventListener('input', () => { S.tracks[k].vol = parseFloat(vol.value); applyGains(); });
  });
}

/* ============================== 播放引擎 ============================== */
function teardownAudio() {
  A.tokens++;
  if (A.ctx) { try { A.ctx.close(); } catch (e) {} }
  A.ctx = null; A.master = null; A.nodes = {}; A.gains = {}; A.ready = false; A.inputTime = 0; A.seekUntil=0;
}

function setEngineStatus(kind, text) {
  const el = $('#engine-status'); if (!el) return;
  el.className = 'engine-status ' + kind;
  if (kind === 'loading') el.innerHTML = `<span class="spinner"></span><span>${esc(text)}</span>`;
  else el.innerHTML = `<span>${kind === 'ok' ? '✓ ' : '⚠ '}${esc(text)}</span>`;
}

async function initAudioForSong() {
  teardownAudio();
  const token = A.tokens;
  const songId = S.songId;
  setEngineStatus('loading', '正在载入 6 条音轨到播放器…');
  const mod = await import('/static/vendor/SignalsmithStretch.mjs');
  if (token !== A.tokens) return;
  const stretch = mod.default;
  const ctx = new (window.AudioContext || window.webkitAudioContext)();
  const master = ctx.createGain();
  master.gain.value = S.masterVol;
  master.connect(ctx.destination);
  A.ctx = ctx; A.master = master; A.nodes = {}; A.gains = {};

  const bufs = [];
  for (const name of TRACK_KEYS) {
    const resp = await fetch(`/api/media/${encodeURIComponent(songId)}/stems/${name}.wav`);
    if (!resp.ok) {
      let msg = `音轨 ${TRACK_META[name].cn} 下载失败`;
      try { msg = (await resp.json()).error || msg; } catch (e) {}
      throw new Error(msg);
    }
    const ab = await resp.arrayBuffer();
    const buf = await ctx.decodeAudioData(ab);
    if (token !== A.tokens) return;
    bufs.push([name, buf]);
    setEngineStatus('loading', `正在载入音轨 ${bufs.length}/6 …`);
  }
  for (const [name, buf] of bufs) {
    // 注意：必须用默认的 1 路输入配置（哪怕不接任何输入线）。传 numberOfInputs:0 会让引擎内部在空闲时读空输入报错、整个节点停摆
    const node = await stretch(ctx, { numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [2] });
    if (token !== A.tokens) return;
    const L = buf.getChannelData(0);
    const R = buf.numberOfChannels > 1 ? buf.getChannelData(1) : L;
    await node.addBuffers([L, R]);
    const g = ctx.createGain();
    node.connect(g);
    g.connect(master);
    A.nodes[name] = node; A.gains[name] = g;
    setEngineStatus('loading', `正在准备播放引擎 ${Object.keys(A.nodes).length}/6 …`);
  }
  if (token !== A.tokens) return;
  A.ready = true;
  applyGains();
  A.nodes.vocals.setUpdateInterval(0.04, t => {
    if (performance.now() >= (A.seekUntil || 0)) A.inputTime = t;
  });
  setEngineStatus('ok', '播放引擎就绪：变速不变调、移调不变速、6 条分轨同步播放');
  setTimeout(() => {
    if (S.screen === 'player') { const el = $('#engine-status'); if (el && el.classList.contains('ok')) el.classList.add('fade'); }
  }, 4000);
}

function applyGains() {
  if (!A.ready || !A.ctx || !A.master) return;
  const anySolo = TRACK_KEYS.some(k => S.tracks[k].solo);
  const now = A.ctx.currentTime;
  A.master.gain.setTargetAtTime(S.masterVol, now, 0.02);
  for (const k of TRACK_KEYS) {
    const t = S.tracks[k];
    const v = (t.muted || (anySolo && !t.solo)) ? 0 : t.vol;
    if (A.gains[k]) A.gains[k].gain.setTargetAtTime(v, now, 0.02);
  }
}

async function enginePlay(from) {
  if (!A.ready || !A.ctx) return;
  const request=++S.playbackRequest;
  stopMelodyPlay();
  await A.ctx.resume();
  if(request!==S.playbackRequest) return;
  applyGains();
  const lt = loopTimes();
  if (lt.loopEnd > lt.loopStart && (from < lt.loopStart || from >= lt.loopEnd)) from = lt.loopStart;
  const t = A.ctx.currentTime + 0.06;
  for (const k of TRACK_KEYS) {
    A.nodes[k].schedule({ output: t, active: true, input: from, rate: S.rate, semitones: S.semitones, loopStart: lt.loopStart, loopEnd: lt.loopEnd });
  }
  S.playing = true;
  S.pos = from; A.inputTime = from;
  updatePlayButton(); startTicker(); updatePlayheadUI();
}

function enginePause() {
  if (!A.ready || !A.ctx || !S.playing) return;
  const t = A.ctx.currentTime + 0.03;
  for (const k of TRACK_KEYS) A.nodes[k].stop(t);
  A.master.gain.cancelScheduledValues(A.ctx.currentTime);
  A.master.gain.setValueAtTime(0,A.ctx.currentTime);
  S.playing = false;
  S.pos = Math.min(dur(), Math.max(0, A.inputTime || S.pos));
  updatePlayButton(); stopTicker(); updatePlayheadUI();
}

function engineSeek(t, direct=false) {
  t = Math.max(0, Math.min(Math.max(0, dur() - 0.02), t));
  S.pos = t; A.inputTime = t;
  if (S.melSynth || S.previewStarting) startMelodyPlay(t);
  if (direct) syncVideo(true);
  if (S.playing && A.ready && A.ctx) {
    A.seekUntil = performance.now() + 120;
    const when = A.ctx.currentTime + 0.04;
    const lt = loopTimes();
    for (const k of TRACK_KEYS) {
      A.nodes[k].schedule({ output: when, active: true, input: t, rate: S.rate, semitones: S.semitones, loopStart: lt.loopStart, loopEnd: lt.loopEnd });
    }
  }
  updatePlayheadUI();
}

/* 播放中改速度 / 移调 / 循环区：不传 input，引擎按已走过的缩放时间自动接上当前位置 */
function engineUpdateLive() {
  if (S.melSynth || S.previewStarting) {startMelodyPlay(S.pos);return;}
  if (!A.ready || !A.ctx || !S.playing) return;
  const lt = loopTimes();
  const t = A.ctx.currentTime + 0.05;
  for (const k of TRACK_KEYS) {
    A.nodes[k].schedule({ output: t, active: true, rate: S.rate, semitones: S.semitones, loopStart: lt.loopStart, loopEnd: lt.loopEnd });
  }
}

async function togglePlay() {
  if (!A.ready) { toast('播放引擎还在载入音轨，稍等一下'); return; }
  if (S.playing) { enginePause(); return; }
  let from = S.pos;
  if (from >= dur() - 0.08) from = 0;
  try { await enginePlay(from); } catch (e) { toast('播放失败：' + e.message, true); }
}

function readPos(raw) {
  // 循环时引擎自动回绕，上报的时间可能比 loopEnd 多出几十毫秒，这里折算回 loopStart 之后
  let t = Math.max(0, raw || 0);
  const lt = loopTimes();
  if (lt.loopEnd > lt.loopStart && t > lt.loopEnd) {
    const len = lt.loopEnd - lt.loopStart;
    if (t < lt.loopEnd + len) t = lt.loopStart + (t - lt.loopEnd);
  }
  return t;
}

function startTicker() {
  stopTicker();
  const step = () => {
    S.raf = null;
    if (!S.playing || !A.ready) return;
    if(S.waveDragging){S.raf=requestAnimationFrame(step);return;}
    const t = readPos(A.inputTime);
    S.pos = t;
    const lt = loopTimes();
    if (!lt.loopEnd && t >= dur() - 0.05) { finishPlayback(); return; }
    updatePlayheadUI();
    S.raf = requestAnimationFrame(step);
  };
  S.raf = requestAnimationFrame(step);
}
function stopTicker() { if (S.raf) { cancelAnimationFrame(S.raf); S.raf = null; } }
function finishPlayback() {
  if (A.ready && A.ctx) {
    const t = A.ctx.currentTime + 0.02;
    for (const k of TRACK_KEYS) A.nodes[k].stop(t);
  }
  S.playing = false; S.pos = dur();
  updatePlayButton(); stopTicker(); updatePlayheadUI();
}

function updatePlayButton() {
  const b = $('#btn-play'); if (!b) return;
  b.textContent = S.playing ? '❚❚ 原曲' : '▶ 原曲';
  b.setAttribute('aria-pressed',String(S.playing));
  b.title = S.playing ? '暂停（空格）' : '播放（空格）';
}

function updatePlayheadUI() {
  const d = dur();
  const cur = $('#t-cur'); if (cur) cur.textContent = fmtTime(Math.min(S.pos, d));
  const b = barAt(S.pos);
  if (b && b.bar !== S.activeBar) setActiveBar(b.bar, true);
  for (const id of ['audio-seek', 'video-seek']) {
    const slider = $('#' + id); if (slider) slider.value = Math.min(S.pos,d);
  }
  syncVideo();
  updateTabPlayhead(b);
  drawWave();
  updateMelodyPos();
}

function syncVideo(force=false) {
  const video = $('#original-video');
  if (!video || !video.readyState || video.error) return;
  if (video.playbackRate !== S.rate) video.playbackRate = S.rate;
  const target = Math.min(S.pos, Number.isFinite(video.duration) ? video.duration : S.pos);
  const active = (S.playing || !!S.melSynth) && !S.waveDragging;
  if (force || (Math.abs(video.currentTime-target) > (active ? .22 : .035) && !video.seeking)) video.currentTime = target;
  if (!active && !video.paused) video.pause();
  if (active && video.paused && !video.ended && !video.seeking) video.play().catch(() => {});
}

function updateTabPlayhead(bar) {
  if (S.view !== 'tab' || !bar) return;
  const line = $(`#tab-sheet .tab-bar[data-bar="${bar.bar}"] .tab-playhead`);
  if (!line) return;
  const width = window.GuitarTab.W;
  const fraction = Math.max(0,Math.min(1,(S.pos-bar.start)/Math.max(.01,bar.end-bar.start)));
  const x = 50 + (width-70)*fraction;
  line.setAttribute('x1',x); line.setAttribute('x2',x);
}

window.addEventListener('resize', () => {
  const bar = S.view === 'tab' ? $('#tab-sheet .tab-bar.active') : null;
  if (bar) bar.scrollIntoView({block:'nearest',inline:'nearest'});
});

function changeSemis(d) {
  S.semitones = Math.max(-6, Math.min(6, S.semitones + d));
  updateSemisUI();
  engineUpdateLive();
}
function updateSemisUI() {
  const el = $('#tr-val'); if (!el) return;
  el.textContent = (S.semitones > 0 ? '+' : '') + S.semitones;
  el.classList.toggle('hl', S.semitones !== 0);
}

function renderTransportValues() {
  const sp = $('#speed'); if (sp) sp.value = String(S.rate);
  const sv = $('#speed-val'); if (sv) sv.textContent = S.rate.toFixed(2) + '×';
  updateSemisUI();
  updatePlayButton();
  const lc = $('#loop-on'); if (lc) lc.checked = S.loop.on;
  updateLoopInfo();
}
function updateLoopInfo() {
  const info = $('#loop-info'); if (!info) return;
  if (S.loop.a != null && S.loop.b != null && S.song) {
    const bars = S.song.analysis.bars;
    const a = bars.find(b => b.bar === S.loop.a), b = bars.find(x => x.bar === S.loop.b);
    if (a && b) {
      info.textContent = `A=第${S.loop.a}小节 → B=第${S.loop.b}小节（${S.loop.b - S.loop.a + 1} 小节，约 ${(b.end - a.start).toFixed(1)} 秒）${S.loop.on ? '' : ' · 循环已关'}`;
      return;
    }
  }
  info.textContent = '还没设 A / B';
}

function setLoopPoint(which) {
  if (!S.song) return;
  const n = S.song.analysis.bars.length;
  const b = barAt(S.playing ? A.inputTime : S.pos);
  if (!b) return;
  const bar = b.bar;
  if (which === 'a') {
    S.loop.a = bar;
    if (S.loop.b == null || S.loop.b <= bar) S.loop.b = bar < n ? bar + 1 : null;
    if (S.loop.b == null) { S.loop.a = null; toast('已经是最后一小节，B 没法排在它后面'); afterLoopChange(); return; }
  } else {
    if (S.loop.a == null) S.loop.a = bar > 1 ? bar - 1 : null;
    if (S.loop.a == null) { toast('第 1 小节没法再往前找起点，请先播放到后面再点 B'); return; }
    if (bar <= S.loop.a) { toast(`B 要排在 A（第 ${S.loop.a} 小节）后面，请播放到更后面再点`); return; }
    S.loop.b = bar;
  }
  S.loop.on = true;
  afterLoopChange();
  toast(`循环已开：A = 第 ${S.loop.a} 小节，B = 第 ${S.loop.b} 小节`);
}

function afterLoopChange() {
  const lc = $('#loop-on'); if (lc) lc.checked = S.loop.on;
  updateLoopInfo();
  renderChordGrid();
  const lt = loopTimes();
  if (S.loop.on && lt.loopEnd > lt.loopStart) {
    if (S.pos < lt.loopStart || S.pos >= lt.loopEnd) {
      if (S.playing) engineSeek(lt.loopStart);
      else { S.pos = lt.loopStart; A.inputTime = lt.loopStart; updatePlayheadUI(); }
    } else engineUpdateLive();
  } else engineUpdateLive();
  drawWave();
}

/* ============================== 波形视图 ============================== */
async function loadPeaks() {
  const sid = S.songId;
  if (!sid) return;
  try {
    const p = await api(`/api/songs/${encodeURIComponent(sid)}/peaks`);
    if (S.route === 'song' && S.songId === sid) {
      S.peaks = p;
      drawWave();
    }
  } catch (e) { /* 波形画不出来不影响播放 */ }
}

function setupWaveCanvas() {
  const cv = $('#wave-canvas'); if (!cv) return;
  const wrap = cv.parentElement;
  const w = Math.max(1, wrap.clientWidth);
  const h = 150;
  const dpr = window.devicePixelRatio || 1;
  cv.width = Math.round(w * dpr);
  cv.height = Math.round(h * dpr);
  cv.style.height = h + 'px';
  S.waveGeom = { w, h, dpr };
}

// 当前波形显示窗口：放大到附近 N 个小节（0=整首）；跟随播放或手动平移
function waveWindowRange() {
  const a = S.song && S.song.analysis;
  const D = Math.max(0.001, dur());
  const bars = S.waveBars == null ? 8 : S.waveBars;
  const center0 = Math.min(S.pos,D);
  if (!bars || !a || !(a.bars && a.bars.length)) return { start: 0, end: D, dur: D };
  const cur = barAt(center0) || a.bars[0];
  let viewDur = (cur.end - cur.start) * bars;
  viewDur = Math.min(D, Math.max(0.8, viewDur));
  const start = Math.max(0, Math.min(D - viewDur, center0 - viewDur / 2));
  return { start, end: start + viewDur, dur: viewDur };
}

function drawWave() {
  const cv = $('#wave-canvas'); if (!cv || !S.song || !S.song.analysis) return;
  if (!S.waveGeom) setupWaveCanvas();
  const g = S.waveGeom; if (!g) return;
  const ctx = cv.getContext('2d');
  const { w, h, dpr } = g;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  const a = S.song.analysis;
  const D = Math.max(0.001, dur());
  const win = waveWindowRange();
  S.waveWin = win;
  const xOf = t => ((t - win.start) / win.dur) * w;

  const light = document.documentElement.dataset.theme === 'light';
  ctx.fillStyle = light ? '#f5f3ee' : '#101118';
  ctx.fillRect(0, 0, w, h);
  const bandH = 42, waveTop = bandH + 12, waveH = h - waveTop - 26, mid = waveTop + waveH / 2;

  // 和弦带（小节内有换和弦时，按切分点把格子拆成前后两段显示）
  for (const b of a.bars) {
    const ef = effBarChords(b);
    const ch = ef.ch;
    const x0 = xOf(b.start), x1 = xOf(b.end), bw = Math.max(1, x1 - x0);
    const active = S.activeBar === b.bar;
    ctx.fillStyle = active ? '#002fa7' : (light ? (b.bar % 2 ? '#e5e9f6' : '#dbe2f2') : (b.bar % 2 ? '#1d2132' : '#171b2a'));
    ctx.fillRect(x0, 0, bw, bandH - 2);
    if (ef.hasEdit || ef.hasEdit2) { ctx.fillStyle = 'rgba(122,167,199,.22)'; ctx.fillRect(x0, 0, bw, bandH - 2); }
    else if (b.prob < LOW_CONF) { ctx.fillStyle = 'rgba(228,185,225,.19)'; ctx.fillRect(x0, 0, bw, bandH - 2); }
    if (active) { ctx.fillStyle = '#91b0ff'; ctx.fillRect(x0, bandH - 5, bw, 3); }
    const drawCh = (txt, xa, xb) => {
      const w = xb - xa;
      if (w <= 12) return;
      const fs = w > 40 ? 13.5 : (w > 26 ? 11.5 : (w > 18 ? 9.5 : 8));
      ctx.fillStyle = active ? '#ffffff' : (light ? '#233352' : '#dce4f9');
      ctx.font = `700 ${fs}px "Segoe UI","Microsoft YaHei",sans-serif`;
      ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
      ctx.fillText(txt, xa + w / 2, bandH / 2 - 2, w - 4);
    };
    if (ef.hasCh2) {
      const xs = xOf(b.start + (b.end - b.start) * ef.split);
      drawCh(ch, x0 + 2, Math.max(x0 + 2, xs - 1));
      drawCh(ef.ch2, Math.min(x1 - 2, xs + 1), x1 - 2);
      ctx.fillStyle = 'rgba(255,255,255,.28)';
      ctx.fillRect(xs - 0.5, 4, 1, bandH - 12);
    } else if (bw > 18) {
      drawCh(ch, x0, x1);
    }
  }

  // 波形（只按当前窗口取峰值，窗口外的不画）
  if (S.peaks && S.peaks.peaks) {
    const peaks = S.peaks.peaks, n = peaks.length;
    ctx.fillStyle = '#748fc8';
    for (let x = 0; x < w; x++) {
      const t0 = win.start + (x / w) * win.dur;
      const t1 = win.start + ((x + 1) / w) * win.dur;
      const i0 = Math.max(0, Math.min(n - 1, Math.floor(t0 / D * n)));
      const i1 = Math.max(i0 + 1, Math.min(n, Math.ceil(t1 / D * n)));
      let mx = 0;
      for (let i = i0; i < i1; i++) if (peaks[i] > mx) mx = peaks[i];
      const bh = Math.max(1, mx * (waveH / 2));
      ctx.fillRect(x, mid - bh, 1, bh * 2);
    }
  } else {
    ctx.fillStyle = '#aab9db';
    ctx.font = '13px "Segoe UI","Microsoft YaHei",sans-serif';
    ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
    ctx.fillText('正在读取波形…', w / 2, mid);
  }

  // 小节线 + 拍点刻度
  ctx.fillStyle = 'rgba(243,234,220,.08)';
  for (const b of a.bars) ctx.fillRect(xOf(b.start), waveTop - 8, 1, waveH + 8);
  if (a.beats) {
    ctx.fillStyle = 'rgba(159,178,223,.36)';
    for (const bt of a.beats) ctx.fillRect(xOf(bt), waveTop + waveH - 7, 1, 7);
  }

  // AB 循环区
  const lt = loopTimes();
  if (S.loop.on && lt.loopEnd > lt.loopStart) {
    const xa = xOf(lt.loopStart), xb = xOf(lt.loopEnd);
    ctx.fillStyle = 'rgba(231,180,231,.14)';
    ctx.fillRect(xa, 0, xb - xa, h);
    ctx.fillStyle = '#e5b7df';
    ctx.fillRect(xa, 0, 2, h);
    ctx.fillRect(xb - 2, 0, 2, h);
    ctx.font = '700 11px "Segoe UI","Microsoft YaHei",sans-serif';
    ctx.textAlign = 'left'; ctx.textBaseline = 'top';
    ctx.fillText('A', xa + 4, bandH + 2);
    ctx.fillText('B', xb - 14, bandH + 2);
  }

  // 播放头
  const px = xOf(Math.min(S.pos, D));
  ctx.fillStyle = light ? '#002fa7' : '#eaf1ff';
  ctx.fillRect(px - 1, 0, 2, h);
  ctx.beginPath();
  ctx.moveTo(px - 6, 0); ctx.lineTo(px + 6, 0); ctx.lineTo(px, 9);
  ctx.closePath(); ctx.fill();

  ctx.fillStyle = light ? '#405171' : 'rgba(232,238,246,.78)';
  ctx.font = '12px Consolas,monospace';
  ctx.textAlign = 'left'; ctx.textBaseline = 'alphabetic';
  ctx.fillText(fmtTime(S.pos) + ' / ' + fmtTime(D), 10, h - 5);
  ctx.textAlign = 'right';
  ctx.fillStyle = 'rgba(139,155,176,.9)';
  ctx.fillText('窗口 ' + fmtTime(win.start) + ' – ' + fmtTime(win.end), w - 10, h - 5);
  const rEl = $('#wave-range');
  if (rEl) {
    const b0 = barAt(Math.min(D, win.start + 0.001)), b1 = barAt(Math.max(0, Math.min(D - 0.001, win.end - 0.001)));
    rEl.textContent = `第 ${b0 ? b0.bar : 1}–${b1 ? b1.bar : a.n_bars} 小节 · ${fmtTime(win.start)}–${fmtTime(win.end)}`;
  }
}

function setView(v) {
  if (v === 'wave') v = 'chord';          // 老的“波形”页已并入和弦页
  S.view = v;
  document.querySelectorAll('#view-switch button').forEach(b => b.classList.toggle('on', b.dataset.view === v));
  const cv = $('#chord-view'), wv = $('#wave-view'), tv = $('#tab-view');
  if (cv) cv.hidden = v !== 'chord';
  if (wv) wv.hidden = false;
  if (tv) tv.hidden = v !== 'tab';
  applyMelodyVisible();
  if (v === 'tab') renderTab();
  else { setupWaveCanvas(); if (S.peaks) drawWave(); else loadPeaks(); }
  const b = barAt(S.pos); if (b) setActiveBar(b.bar, true);
}

/* ============================== 模型与占用 ============================== */
function sysinfoHTML(info) {
  const models = (info.models || []).map(m => `<tr>
      <td><b>${esc(m.name)}</b></td>
      <td class="num">${m.size_mb > 0 ? m.size_mb + ' MB' : '未安装'}</td>
    </tr>`).join('');
  const runtime = info.runtime?.[0]?.size_mb;
  const st = info.storage || {};
  return `<div class="sys-total"><span class="muted">模型文件合计</span><b>${info.total_model_mb} MB</b></div>
    <table class="sys-table"><tbody>${models}</tbody></table>
    <table class="sys-table"><tbody>
      <tr><td>曲库 · ${st.songs ?? 0} 首</td><td class="num">${st.songs_mb ?? 0} MB</td></tr>
      <tr><td>分轨文件</td><td class="num">${st.stems_mb ?? 0} MB</td></tr>
      <tr><td>运行环境</td><td class="num">${runtime == null ? '计算中…' : Math.round(runtime) + ' MB'}</td></tr>
    </tbody></table>`;
}

async function openSysinfoModal() {
  if ($('#sys-modal')) return;
  const mask = document.createElement('div');
  mask.className = 'modal-mask'; mask.id = 'sys-modal';
  mask.innerHTML = `<div class="modal"><h2>模型与磁盘占用 <button class="icon-btn" id="sys-close" title="关闭">✕</button></h2>
    <div id="sys-body"><div class="muted small" style="padding:14px 0"><span class="spinner"></span> 正在统计…</div></div></div>`;
  document.body.appendChild(mask);
  mask.addEventListener('mousedown', e => { if (e.target === mask) mask.remove(); });
  mask.querySelector('#sys-close').addEventListener('click', () => mask.remove());
  const fill = async (tries) => {
    try {
      const info = await api('/api/sysinfo');
      const b = mask.querySelector('#sys-body'); if (!b) return;
      b.innerHTML = sysinfoHTML(info);
      const pending = (info.runtime || []).some(r => r.size_mb == null);
      if (pending && tries > 0) setTimeout(() => { if (document.body.contains(mask)) fill(tries - 1); }, 1500);
    } catch (e) {
      const b = mask.querySelector('#sys-body');
      if (b) b.innerHTML = `<p class="err-text">统计失败：${esc(e.message)}</p>`;
    }
  };
  fill(15);
}

/* ============================== 全局监听 & 启动 ============================== */
document.addEventListener('mousedown', e => {
  const picker = $('#chord-picker');
  if (picker && !picker.contains(e.target) && !e.target.closest('#chord-view .cell')) closePicker();
  const menu = $('#export-menu');
  if (menu && !menu.hidden && !e.target.closest('.menu-wrap')) menu.hidden = true;
});

window.addEventListener('keydown', e => {
  if (e.key === 'Escape') {
    closePicker();
    const m = $('#export-menu'); if (m) m.hidden = true;
    const sm = $('#sys-modal'); if (sm) sm.remove();
    return;
  }
  if (S.screen !== 'player') return;
  const tag = (e.target && e.target.tagName ? e.target.tagName : '').toUpperCase();
  const typing = tag === 'INPUT' || tag === 'SELECT' || tag === 'TEXTAREA';
  if (e.code === 'Space' && !e.repeat && !typing) { e.preventDefault(); togglePlay(); return; }
  if (!typing && !$('#chord-picker')) {
    if (e.key === 'ArrowLeft') { e.preventDefault(); engineSeek(S.pos - 2); }
    if (e.key === 'ArrowRight') { e.preventDefault(); engineSeek(S.pos + 2); }
  }
});

window.addEventListener('hashchange', route);
// 方便在浏览器控制台里看状态 / 排查问题
window.__pu = { S, A };
document.addEventListener('detap-theme-change', drawWave);
route();
