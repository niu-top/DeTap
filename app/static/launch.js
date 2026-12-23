import { readRecentProjects } from './recent-projects.js';

const launchBackgroundVideo = '/static/brand/launch-background.mp4';
const musicLines = [
  'Silence keeps time, too.',
  'A rest is part of the song.',
  'Nothing rings forever.',
  'Listen past the first note.',
  'The pause changes everything.',
  'Tone begins at the touch.',
  'The beat can bend.',
  'An echo has its own timing.',
  'Some notes are meant to wait.',
  'Tempo changes what we notice.',
  'The bass tells another story.',
  'A chord leaves room for doubt.',
  'The room plays along.',
  'Not every phrase needs an answer.',
  'Rhythm lives between the notes.',
  'An open string remembers.',
  'Delay turns endings into beginnings.',
  'What fades still shapes the sound.',
  'A melody can outlast its words.',
  'A loop makes the familiar strange.',
  'The same note can say more.',
  'A riff is a question in disguise.',
  'The last note colors the first.',
  'Resonance is a kind of memory.',
  'A song borrows time from silence.',
  'The ear finds its own downbeat.',
  'Two notes can change the room.',
  'The space between beats matters.'
];
const projectStages = {
  pending:'待分析', queued:'排队中', prepare:'准备音频', separate:'正在分轨',
  chords:'识别和弦', beats:'检测节拍', aggregate:'整理结果', done:'已完成', error:'分析失败'
};

function openedLabel(value, now) {
  const date = new Date(value);
  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);
  const day = date.toDateString();
  const time = date.toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
  if (day === now.toDateString()) return '今天 ' + time;
  if (day === yesterday.toDateString()) return '昨天 ' + time;
  return date.toLocaleDateString('zh-CN', date.getFullYear() === now.getFullYear()
    ? {month:'numeric',day:'numeric'} : {year:'numeric',month:'numeric',day:'numeric'}) + ' ' + time;
}

function startMusicTicker(element, reducedMotion) {
  let index = 0;
  let count = 0;
  let erasing = false;
  let timer;

  function tick() {
    const line = musicLines[index];
    count += erasing ? -1 : 1;
    element.textContent = line.slice(0,count);
    let delay = erasing ? 34 : 70;
    if (!erasing && count === line.length) {
      erasing = true;
      delay = 2400;
    } else if (erasing && count === 0) {
      erasing = false;
      index = (index + 1) % musicLines.length;
      delay = 420;
    }
    timer = setTimeout(tick,delay);
  }

  function sync() {
    clearTimeout(timer);
    if (reducedMotion.matches) {
      element.textContent = musicLines[index];
      count = 0;
      erasing = false;
    } else if (!document.hidden) {
      element.textContent = musicLines[index].slice(0,count);
      timer = setTimeout(tick, count === 0 ? 280 : 450);
    }
  }
  reducedMotion.addEventListener('change',sync);
  document.addEventListener('visibilitychange',sync);
  sync();
  return () => {
    clearTimeout(timer);
    reducedMotion.removeEventListener('change',sync);
    document.removeEventListener('visibilitychange',sync);
  };
}

export function renderLaunch(app, themeControl) {
  app.innerHTML = `
    <header class="launch-header">
      <a class="detap-brand" href="/" aria-label="DeTap 启动页"><img src="/static/brand/detap-wordmark.svg" alt="DeTap" width="124" height="36"></a>
      <div class="launch-ticker" aria-hidden="true" lang="en"><span id="launch-ticker-text"></span></div>
      ${themeControl}
    </header>
    <main class="launch-layout">
      <section id="dropzone" class="launch-scene" aria-labelledby="launch-title">
        <div class="launch-art" aria-hidden="true">
          <video class="scene-video" muted loop playsinline preload="none" hidden></video>
          <div class="scene-stars"><i></i><i></i><i></i><i></i><i></i></div>
          <div class="scene-meteors"><i></i><i></i><i></i></div>
          <div class="scene-grid"></div>
          <div class="scene-sweep"></div>
        </div>
        <div class="launch-content">
          <h1 id="launch-title" lang="en">Decode the Tap.<br>Reverse the Melody.</h1>
          <p class="launch-tagline" lang="en">Every sound leaves a trace.</p>
          <input type="file" id="file-input" accept="audio/*,video/mp4,video/webm,.mkv" hidden>
          <div class="launch-primary">
            <button type="button" class="launch-pick" id="btn-pick"><span aria-hidden="true">＋</span>导入音视频</button>
            <a id="entry-library" href="/library">进入曲库 <span aria-hidden="true">↗</span></a>
          </div>
          <div class="up-progress" id="up-progress" hidden><div class="bar"><i id="up-bar"></i></div><div class="small muted" id="up-text"></div></div>
        </div>
      </section>
      <aside class="launch-rail" aria-label="项目动态和沈栀">
        <section class="launch-console" aria-labelledby="console-title">
          <div class="console-title"><h2 id="console-title">DeTap.log</h2><span id="console-state" role="status">连接中</span></div>
          <div class="console-summary">
            <span class="console-record" aria-hidden="true"></span>
            <div><h3 id="console-heading">最近打开</h3><p id="console-summary">正在读取项目</p></div>
          </div>
          <ul id="launch-log" aria-label="近期项目"></ul>
        </section>
        <div class="launch-figure">
          <img class="launch-figure-mark" src="/static/brand/detap-icon.svg" alt="" width="357" height="357">
          <img class="launch-mascot" src="/static/brand/shenzhi-lean.png" alt="沈栀靠在 DeTap 标志上">
        </div>
      </aside>
    </main>`;

  const lines = app.querySelector('#launch-log');
  const state = app.querySelector('#console-state');
  const heading = app.querySelector('#console-heading');
  const summary = app.querySelector('#console-summary');
  const record = app.querySelector('.console-record');
  let disposed = false, previous = '';
  let pending = false;
  function projectRow(song, label, openedAt) {
    const item = document.createElement('li');
    const link = document.createElement('a');
    link.href = '/library#/song/' + encodeURIComponent(song.id);
    const title = document.createElement('strong');
    title.textContent = song.title;
    const detail = document.createElement(openedAt ? 'time' : 'span');
    if (openedAt) detail.dateTime = new Date(openedAt).toISOString();
    detail.textContent = label;
    detail.title = song.message || '';
    link.append(title,detail);
    item.append(link);
    if (!['pending','done','error'].includes(song.status)) {
      const progress = document.createElement('progress');
      progress.max = 100;
      progress.value = Math.max(0,Math.min(100,Number(song.percent) || 0));
      progress.setAttribute('aria-label', song.title + '的分析进度');
      detail.textContent += ` · ${Math.round(progress.value)}%`;
      item.append(progress);
    }
    return item;
  }

  async function poll() {
    if (disposed || pending || document.hidden) return;
    pending = true;
    try {
      const response = await fetch('/api/songs',{cache:'no-store'});
      if (!response.ok) throw new Error('library unavailable');
      const {songs} = await response.json();
      if (disposed) return;
      const active = songs.filter(song=>!['pending','done','error'].includes(song.status));
      const byId = new Map(songs.map(song=>[song.id,song]));
      const recent = readRecentProjects().filter(entry=>byId.has(entry.id));
      const opened = new Map(recent.map(entry=>[entry.id,entry.openedAt]));
      const shown = recent.length ? recent.map(entry=>byId.get(entry.id)) : songs;
      const now = new Date();
      const rows = [...new Set([...active,...shown])].slice(0,3).map(song=>{
        const openedAt = ['pending','done','error'].includes(song.status) ? opened.get(song.id) : undefined;
        const label = openedAt ? openedLabel(openedAt,now) : (projectStages[song.status] || '处理中');
        return {song,label,openedAt};
      });
      const snapshot = JSON.stringify(rows);
      if (snapshot!==previous) lines.replaceChildren(...rows.map(({song,label,openedAt})=>projectRow(song,label,openedAt)));
      previous = snapshot;
      state.textContent = active.length ? '分析中' : '就绪';
      heading.textContent = recent.length || !songs.length ? '最近打开' : '最近项目';
      summary.textContent = `曲库共 ${songs.length} 个项目`;
      record.classList.toggle('is-spinning',active.length > 0);
    } catch {
      if (!disposed) {
        state.textContent = '未连接';
        record.classList.remove('is-spinning');
      }
    } finally { pending=false; }
  }
  poll();
  const timer = setInterval(poll,3500);

  const video = app.querySelector('.scene-video');
  const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');
  const stopMusicTicker = startMusicTicker(app.querySelector('#launch-ticker-text'),reducedMotion);
  function syncBackgroundVideo() {
    if (!launchBackgroundVideo || reducedMotion.matches || document.hidden) {
      video.pause();
      if (reducedMotion.matches) video.hidden = true;
      return;
    }
    if (!video.hasAttribute('src')) video.src = launchBackgroundVideo;
    video.play().then(() => {
      if (!disposed && !reducedMotion.matches) video.hidden = false;
    }).catch(() => { video.hidden = true; });
  }
  video.addEventListener('error', () => { video.hidden = true; });
  if (launchBackgroundVideo) {
    reducedMotion.addEventListener('change', syncBackgroundVideo);
    document.addEventListener('visibilitychange', syncBackgroundVideo);
    syncBackgroundVideo();
  }
  return () => {
    disposed = true;
    clearInterval(timer);
    stopMusicTicker();
    reducedMotion.removeEventListener('change', syncBackgroundVideo);
    document.removeEventListener('visibilitychange', syncBackgroundVideo);
    video.pause();
  };
}
