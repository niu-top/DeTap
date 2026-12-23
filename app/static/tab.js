/*
 * 六线谱（和弦指法图版）生成：根据逐小节和弦名 + 常见节奏型，画出六线谱样式的伪 TAB。
 * 说明：每个音不是从录音里听出来的，而是把和弦指法按节奏型摆到六线谱上（吉他手照着能弹的「和弦六线谱」）。
 * 纯前端、无依赖，同时可在 Node 里 require 做自测。
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.GuitarTab = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  var PC = { C: 0, 'C#': 1, D: 2, 'D#': 3, E: 4, F: 5, 'F#': 6, G: 7, 'G#': 8, A: 9, 'A#': 10, B: 11 };
  var NAMES = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B'];
  // 标准调弦 6→1 弦的空弦音级：E A D G B E
  var OPEN_PC = [4, 9, 2, 7, 11, 4];

  // 11 种和弦性质的横按/开放模板：E 型=根音在第 6 弦，A 型=根音在第 5 弦；数字是相对根音品位的偏移，-1 表示这根弦不弹
  var TEMPLATES = {
    '':     { E: [0, 2, 2, 1, 0, 0],   A: [-1, 0, 2, 2, 2, 0] },
    'm':    { E: [0, 2, 2, 0, 0, 0],   A: [-1, 0, 2, 2, 1, 0] },
    '7':    { E: [0, 2, 0, 1, 0, 0],   A: [-1, 0, 2, 0, 2, 0] },
    'm7':   { E: [0, 2, 0, 0, 0, 0],   A: [-1, 0, 2, 0, 1, 0] },
    'maj7': { E: [0, 2, 1, 1, 0, 0],   A: [-1, 0, 2, 1, 2, 0] },
    'sus2': { E: [0, 2, 4, 4, 0, 0],   A: [-1, 0, 2, 2, 0, 0] },
    'sus4': { E: [0, 2, 2, 2, 0, 0],   A: [-1, 0, 2, 2, 3, 0] },
    'dim':  { E: [0, 1, 2, 0, -1, -1], A: [-1, 0, 1, 2, 1, -1] },
    'dim7': { E: [0, 1, 2, 0, 2, -1],  A: [-1, 0, 1, 2, 1, 2] },
    'm7b5': { E: [0, 1, 2, 0, 3, -1],  A: [-1, 0, 1, 0, 1, -1] },
    'aug':  { E: [0, 3, 2, 1, 1, 0],   A: [-1, 0, 3, 2, 2, 1] }
  };

  // 各性质应有的音程（相对根音，半音）；用于自测指法里有没有混进不属于这个和弦的音
  var INTERVALS = {
    '': [0, 4, 7], 'm': [0, 3, 7], '7': [0, 4, 7, 10], 'm7': [0, 3, 7, 10], 'maj7': [0, 4, 7, 11],
    'sus2': [0, 2, 7], 'sus4': [0, 5, 7], 'dim': [0, 3, 6], 'dim7': [0, 3, 6, 9], 'm7b5': [0, 3, 6, 10], 'aug': [0, 4, 8]
  };

  // 节奏型：four=一小节 4 拍用的 8 个八分位置，two=一小节 2 拍用的 4 个八分位置
  var PATTERNS = {
    arp5321: { label: '分解 5321', type: 'arp', four: [5, 3, 2, 1, 5, 3, 2, 1], two: [5, 3, 2, 1] },
    arp53231323: { label: '分解 53231323', type: 'arp', four: [5, 3, 2, 3, 1, 3, 2, 3], two: [5, 3, 2, 3] },
    strum8: { label: '扫弦（八分上下）', type: 'strum', four: ['↓', '↑', '↓', '↑', '↓', '↑', '↓', '↑'], two: ['↓', '↑', '↓', '↑'] }
  };

  function parseName(name) {
    if (!name || name === 'N') return null;
    var m = /^([A-G]#?)(.*)$/.exec(String(name).trim());
    if (!m) return null;
    var pc = PC[m[1]];
    var suffix = m[2] || '';
    if (suffix === 'M' || suffix === 'maj') suffix = '';
    if (!TEMPLATES[suffix] || pc === undefined) return null;
    return { pc: pc, suffix: suffix, name: m[1] + suffix };
  }

  // 移调：把和弦名整体升降若干个半音（变调夹时把实际和弦换成指法和弦）
  function transpose(name, semis) {
    var p = parseName(name);
    if (!p) return name;
    return NAMES[(p.pc + semis + 120) % 12] + p.suffix;
  }

  // 给出一个和弦名（指法名）的六弦品位：返回 { shape:'E'|'A', frets:[6弦..1弦], base:根音品位 }；认不出返回 null
  function fingering(name) {
    var p = parseName(name);
    if (!p) return null;
    var t = TEMPLATES[p.suffix];
    var cands = [];
    ['E', 'A'].forEach(function (shape) {
      var rootIdx = shape === 'E' ? 0 : 1;
      var base = (p.pc - OPEN_PC[rootIdx] + 12) % 12;
      var frets = t[shape].map(function (off) { return off < 0 ? -1 : base + off; });
      var pressed = frets.filter(function (f) { return f > 0; });
      if (!pressed.length) return;
      var hi = Math.max.apply(null, pressed), lo = Math.min.apply(null, pressed);
      if (hi > 12 || hi - lo > 4) return;          // 超过 12 品或跨度太大（手指够不着）就不要
      cands.push({ shape: shape, frets: frets, base: base });
    });
    if (!cands.length) return null;
    // 优先开放把位（base=0），其次品位低的
    cands.sort(function (a, b) { return (a.base - b.base) || (a.shape === 'E' ? -1 : 1); });
    return cands[0];
  }

  // ---- 绘图参数（深色主题，和网页一致；主音页每小节卡只有一排六线＝主音，不再画模板节奏型伴奏） ----
  var W = 320, H = 174;
  var X0 = 42, X1 = W - 12;
  var MEL_TOP = 50, LINE_GAP = 13;
  const SCREEN_COLORS = Object.fromEntries(['line', 'text', 'sub', 'acc', 'mask'].map(key => [key, 'var(--tab-' + key + ')']));
  var COL = { line: '#7683a4', sep: '#444f6d', text: '#f5f7ff', sub: '#b7c5e1', acc: '#a9bdff', mask: '#121624' };
  const TECH_LABELS = {H:'击弦',P:'勾弦',S:'滑音',B:'推弦',V:'揉弦',T:'点弦',PM:'掌根闷音',NH:'自然泛音',AH:'人工泛音',X:'死音',TR:'轮拨'};

  function esc(s) {
    return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  // 把逐小节和弦整理成六线谱用的每小节模型
  // bars: [{bar, start, end, chord, chord2, split}]；opts: {bpm, capo, pattern}
  function buildBars(bars, opts) {
    opts = opts || {};
    var capo = opts.capo || 0;
    var pat = PATTERNS[opts.pattern] || PATTERNS.arp5321;
    var spb = 60 / (opts.bpm || 100);          // 每拍秒数
    return (bars || []).map(function (b) {
      var dur = b.end - b.start;
      var beats = Math.max(1, Math.min(8, Math.round(dur / spb)));
      var seq = beats <= 2 ? pat.two : pat.four;
      var n = seq.length;
      var ch2 = b.chord2 || '';
      var split = (typeof b.split === 'number' && b.split > 0.05 && b.split < 0.95) ? b.split : 0.5;
      var use = function (name) {
        var shapeName = capo ? transpose(name, -capo) : name;
        return { name: name, shapeName: shapeName, fingering: fingering(shapeName) };
      };
      var c1 = use(b.chord);
      var c2 = ch2 ? use(ch2) : null;
      var slots = [];
      for (var i = 0; i < n; i++) {
        var pos = (i + 0.5) / n;
        var cur = (c2 && pos >= split) ? c2 : c1;
        var slot = { pos: pos, idx: i, chord: cur, mark: null, str: null, fret: null };
        if (pat.type === 'strum') {
          slot.mark = seq[i];
        } else {
          slot.str = seq[i];
          if (cur.fingering) {
            var f = cur.fingering.frets[6 - seq[i]];
            if (f !== -1) slot.fret = f;
          }
        }
        slots.push(slot);
      }
      return { bar: b.bar, beats: beats, nSlots: n, c1: c1, c2: c2, split: split, slots: slots, pattern: pat };
    });
  }

  // 标准调弦 1→6 弦空弦音高（MIDI）：E4 B3 G3 D3 A2 E2
  var OPEN_MIDI = [64, 59, 55, 50, 45, 40];

  // 把主旋律音符分配到吉他的弦和品（动态规划：换把尽量平滑、不跑太高的把位）
  // notes: [{midi, bar, beat, ...}]；opts: {capo}；返回 { byBar: {bar:[{string,fret,midi,beat}]}, assigned, skipped }
  function assignMelody(notes, opts) {
    opts = opts || {};
    var capo = opts.capo || 0;
    var maxFret = 24;
    function cands(midi) {
      var out = [];
      for (var s = 1; s <= 6; s++) {
        var f = midi - OPEN_MIDI[s - 1] - capo;
        if (f >= 0 && f <= maxFret) out.push({ string: s, fret: f });
      }
      return out;
    }
    var layers = [], layerNote = [];
    for (var i = 0; i < (notes || []).length; i++) {
      var note = notes[i];
      var cs = cands(note.midi);
      if (!cs.length) continue;   // 超出吉他音域（按变调夹换算后无可用弦/品）的音符跳过，layerNote 只记可弹音符的下标
      var prev = (i > 0 && layers.length && layerNote[layerNote.length - 1] === i - 1) ? layers[layers.length - 1] : null;
      var st = cs.map(function (c) {
        var preference = !note.edited && note.suggested_string === c.string &&
          note.suggested_fret === c.fret + capo ? -0.6 : 0;
        // 起始就偏向低把位（空弦/前几品），别一上来跑高把位
        if (!prev) {
          var hi0 = c.fret > 5 ? (c.fret - 5) * 1.5 : 0;
          return { string: c.string, fret: c.fret, cost: c.fret * 0.5 + hi0 + (c.string >= 5 ? 0.25 : 0) + preference, prev: -1 };
        }
        var best = null;
        for (var j = 0; j < prev.length; j++) {
          var p = prev[j];
          var d = Math.abs(p.fret - c.fret);
          // 指尖移动按距离加权；一次跨 4 品以上重罚（不许大跳把位）；每多一品也加低把位偏好
          var hi = c.fret > 5 ? (c.fret - 5) * 1.3 : 0;
          const legato = ['H','P','S'].includes(note.tech);
          const sameString = p.string===c.string && (note.tech!=='S' || Math.min(p.fret,c.fret)>0);
          var cost = p.cost + d * 1.4 + (d >= 4 ? (d - 3) * 3.0 : 0)
            + (p.string !== c.string ? 0.35 : 0) + c.fret * 0.45 + hi + (c.string >= 5 ? 0.15 : 0) + preference;
          if (legato && !sameString) cost += 12;
          if (!best || cost < best.cost) best = { cost: cost, prev: j };
        }
        return { string: c.string, fret: c.fret, cost: best.cost, prev: best.prev };
      });
      layers.push(st);
      layerNote.push(i);
    }
    // 回溯得到每个音符选的弦/品（不能弹的音符留空）
    var pick = new Array(notes.length).fill(null);
    var nextIdx = -1;
    for (var L = layers.length - 1; L >= 0; L--) {
      var arr = layers[L];
      var k = nextIdx >= 0 ? nextIdx : 0;
      if (nextIdx < 0) {
        for (var q = 1; q < arr.length; q++) if (arr[q].cost < arr[k].cost) k = q;
      }
      var ni = layerNote[L];
      pick[ni] = { string: arr[k].string, fret: arr[k].fret };
      nextIdx = arr[k].prev;
    }
    var byBar = {}, assigned = 0, skipped = 0;
    for (var n = 0; n < (notes || []).length; n++) {
      var p = pick[n];
      if (!p) { skipped++; continue; }
      assigned++;
      var nt = notes[n];
      const old = pick[n-1];
      let tech = nt.tech;
      if (['H','P','S'].includes(tech)) {
        const valid = old && old.string===p.string && (tech==='H' ? p.fret>old.fret :
          tech==='P' ? p.fret<old.fret : p.fret!==old.fret && Math.min(old.fret,p.fret)>0);
        if (!valid && !nt.tech_manual) tech='';
      }
      (byBar[nt.bar] = byBar[nt.bar] || []).push({...nt,string:p.string,fret:p.fret,tech});
    }
    return { byBar: byBar, assigned: assigned, skipped: skipped };
  }

  // 一小节的 SVG 内部元素（viewBox 0 0 320 152）：主音页只画主音六线谱（每小节上方是和弦名）
  function barInner(m, opts) {
    opts = opts || {};
    const colors = opts.themed ? SCREEN_COLORS : COL;
    var s = [];
    function chordLabel(c, anchor, x) {
      if (!c) return;
      s.push('<text x="' + x + '" y="21" text-anchor="' + anchor + '" font-size="16" font-weight="700" fill="' + colors.text + '">' + esc(c.name) + '</text>');
      if (opts.capo && c.shapeName !== c.name) {
        var lx = anchor === 'middle' ? x + 58 : x + 14;
        s.push('<text x="' + lx + '" y="21" font-size="10.5" fill="' + colors.acc + '">指法 ' + esc(c.shapeName) + '</text>');
      }
    }
    // 小节标题：和弦名（两和弦时按切分点左右排开）
    if (m.c2) {
      var xsp = X0 + (X1 - X0) * m.split;
      chordLabel(m.c1, 'start', 14);
      chordLabel(m.c2, 'start', xsp + 6);
    } else {
      chordLabel(m.c1, 'middle', W / 2);
    }
    // 六条弦线（最上面是 1 弦）
    for (var i = 0; i < 6; i++) {
      var y = MEL_TOP + i * LINE_GAP;
      s.push('<line x1="' + (opts.continuous && !opts.first ? 0 : X0) + '" y1="' + y + '" x2="' + (opts.continuous ? W : X1) + '" y2="' + y + '" stroke="' + colors.line + '" stroke-width="1"/>');
    }
    if (!opts.continuous || opts.first) s.push('<text x="13" y="46" font-size="10" font-weight="700" fill="' + colors.sub + '">T</text><text x="13" y="59" font-size="10" font-weight="700" fill="' + colors.sub + '">A</text><text x="13" y="72" font-size="10" font-weight="700" fill="' + colors.sub + '">B</text>');
    const barlines = opts.continuous ? (opts.first ? [X0,W-1] : [W-1]) : [X0,X1];
    for (const x of barlines) s.push(`<line x1="${x}" x2="${x}" y1="${MEL_TOP}" y2="${MEL_TOP+5*LINE_GAP}" stroke="${colors.line}"/>`);
    // 小节内切分线
    if (m.c2) {
      var xsd = X0 + (X1 - X0) * m.split;
      s.push('<line x1="' + xsd + '" y1="' + (MEL_TOP - 4) + '" x2="' + xsd + '" y2="' + (MEL_TOP + 5 * LINE_GAP + 4) + '" stroke="' + colors.acc + '" stroke-width="1" stroke-dasharray="3 3" opacity="0.65"/>');
    }
    // 主音音符（绿色数字，按量化拍位落在对应弦线上）
    if (opts.melodyByBar) {
      renderNotes(s, opts.melodyByBar[m.bar] || [], m.beats || 4, colors);
    }
    // 小节号
    s.push('<text x="' + X0 + '" y="' + (H - 6) + '" font-size="10" fill="' + colors.sub + '">' + m.bar + '</text>');
    return s.join('');
  }

  function renderNotes(s, notes, beats, colors) {
    const xAt = units => X0+8+(X1-X0-16)*units/(beats*4);
    const line = (x,y,endX,endY,width=1) =>
      `<path d="M${x} ${y} L${endX} ${endY}" stroke="${colors.text}" stroke-width="${width}" fill="none"/>`;
    const text = (x,y,value,size=12) =>
      `<text x="${x}" y="${y}" text-anchor="middle" font-size="${size}" fill="${colors.text}">${esc(value)}</text>`;
    const values = [16,12,8,6,4,3,2,1];
    const flags = value => value<=1 ? 2 : value<=3 ? 1 : 0;
    const events = [];
    function append(start,end,note) {
      for (let position=start;position<end;) {
        const length=values.find(value=>value<=end-position);
        events.push({position,length,note,tied:!!note && position>start});
        position+=length;
      }
    }
    let cursor = 0;
    notes.forEach((note,index)=>{
      const start = Math.max(0,Math.min(beats*4-1,Math.round(note.beat*4)));
      const next = index+1<notes.length ? Math.max(start+1,Math.round(notes[index+1].beat*4)) : beats*4;
      append(cursor,start,null);
      const end=Math.min(beats*4,next,start+Math.max(1,Math.round((note.qdur||.25)*4)));
      append(start,end,note);
      cursor=Math.max(cursor,end);
    });
    append(cursor,beats*4,null);
    let previous;
    events.forEach((event,index)=>{
      const {position,length,note,tied}=event;
      const x=xAt(position), beamY=149;
      const dotted=[3,6,12].includes(length);
      if(!note){
        if(length>=8) {
          s.push(`<path d="M${x-6} 137 h12" stroke="${colors.text}"/><rect x="${x-4}" y="${length===16?137:133}" width="8" height="4" fill="${colors.text}"/>`);
        } else if(length>=4) {
          s.push(`<path d="M${x-2} 123 l5 5 -5 5 4 5 q-7-2 -3 5" fill="none" stroke="${colors.text}" stroke-width="1.6"/>`);
        } else {
          s.push(line(x-2,143,x+4,127,1.3));
          for(let flag=0;flag<flags(length);flag++) {
            const y=128+flag*6;
            s.push(`<circle cx="${x-2}" cy="${y}" r="2" fill="${colors.text}"/>${line(x-1,y,x+3,y-1)}`);
          }
        }
        if(dotted) s.push(text(x+8,137,'·',14));
        previous=null;
        return;
      }
      const y=MEL_TOP+(note.string-1)*LINE_GAP;
      const tech=tied?'':note.tech;
      if (tied || (tech && ['H','P','S'].includes(tech) && previous)) {
        const from=previous?.x ?? X0;
        if(tech==='S') s.push(line(from+7,y+5,x-7,y-5));
        else s.push(`<path d="M${from} ${y-8} Q${(from+x)/2} ${y-24} ${x} ${y-8}" stroke="${colors.text}" fill="none"/>`);
      }
      if(tech && TECH_LABELS[tech] && tech!=='X') {
        const label={S:'sl.',B:'b↑',V:'~',PM:'P.M.',NH:'N.H.',AH:'A.H.',TR:'tr.'}[tech] || tech;
        s.push(`<g class="tab-tech" data-tech="${tech}"><title>${TECH_LABELS[tech]}${note.tech_manual?' · 手动':' · 自动候选'}</title>${text(x,y-11,label+(note.tech_manual?'':'?'),9)}</g>`);
      }
      s.push(`<g class="tab-note" data-oi="${tied?'':Number(note.oi)}"><title>${esc(note.name)} · ${length/4} 拍</title><rect x="${x-7}" y="${y-6}" width="14" height="12" fill="${colors.mask}"/>${text(x,y+4,note.tech==='X'?'×':note.fret,12)}</g>`);
      if(length<16) s.push(line(x,121,x,flags(length)?beamY:length>=8?136:143));
      const next=events[index+1], prior=events[index-1];
      for(let beam=0;beam<flags(length);beam++){
        const nextOnBeat=next?.note && flags(next.length)>beam && Math.floor(next.position/4)===Math.floor(position/4);
        const priorOnBeat=prior?.note && flags(prior.length)>beam && Math.floor(prior.position/4)===Math.floor(position/4);
        const by=beamY-beam*4;
        if(nextOnBeat) s.push(line(x,by,xAt(next.position),by,2));
        else if(!priorOnBeat) s.push(line(x,by,x+6,by-4,2));
      }
      if(dotted) s.push(text(x+6,136,'·',14));
      previous={x};
    });
  }

  // 生成整首歌的独立 SVG（用于导出）
  function exportSvg(models, opts) {
    opts = opts || {};
    var perRow = 4, gap = 10;
    var rows = Math.ceil(models.length / perRow);
    var totalW = perRow * W + (perRow + 1) * gap;
    var totalH = rows * (H + gap) + gap + 34;
    var out = [];
    out.push('<svg xmlns="http://www.w3.org/2000/svg" width="' + totalW + '" height="' + totalH + '" viewBox="0 0 ' + totalW + ' ' + totalH + '">');
    out.push('<rect width="100%" height="100%" fill="#121624"/>');
    out.push('<text x="' + gap + '" y="24" font-size="15" font-weight="700" fill="' + COL.text + '" font-family="Microsoft YaHei,Segoe UI,sans-serif">' + esc(opts.title || '六线谱') + (opts.capo ? ' · 变调夹 ' + opts.capo + ' 品' : '') + '</text>');
    out.push('<g font-family="Microsoft YaHei,Segoe UI,sans-serif">');
    models.forEach(function (m, idx) {
      var r = Math.floor(idx / perRow), c = idx % perRow;
      var tx = gap + c * (W + gap), ty = 34 + gap + r * (H + gap);
      out.push('<g transform="translate(' + tx + ',' + ty + ')">' + barInner(m, opts) + '</g>');
    });
    out.push('</g></svg>');
    return out.join('');
  }

  return {
    PC: PC, NAMES: NAMES, OPEN_PC: OPEN_PC, TEMPLATES: TEMPLATES, INTERVALS: INTERVALS, PATTERNS: PATTERNS,
    W: W, H: H, COL: COL, TECH_LABELS: TECH_LABELS,
    parseName: parseName, transpose: transpose, fingering: fingering,
    buildBars: buildBars, barInner: barInner, exportSvg: exportSvg,
    assignMelody: assignMelody, OPEN_MIDI: OPEN_MIDI
  };
});
