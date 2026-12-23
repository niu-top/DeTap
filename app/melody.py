# -*- coding: utf-8 -*-
"""主旋律提取（第一版：人声/单旋律源 → 音符事件 → 简谱级数 + MIDI）。

思路：
  1. 优先用分轨里的 vocals；人声能量太低（纯器乐/伴奏音频）时退到 piano/other/guitar 里最强的一轨，并在结果里如实标 source；
  2. librosa.pyin 逐帧估基频（C2–C6），中值滤波 + 稳定器去颤音毛刺，合并短暂断音，切成音符；
  3. 用分析结果里的拍点把起止时间量化到十六分音符网格，挂上小节号和简谱级数（小调按关系大调用 1=…，即 A 小调按 1=C 记）；
  4. 输出 melody.json（含原始秒级时间，播放高亮用），并可用 pretty_midi 导出 .mid。
"""
import io
import json
import os
import time
from pathlib import Path

import numpy as np

SR = 22050
HOP = 256
TECHNIQUE_VERSION = 2
TECHNIQUES = {"H","P","S","B","V","T","PM","NH","AH","X","TR"}
FMIN = 65.41      # C2
FMAX = 1046.5     # C6
NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
# 相对简谱主音的半音 → 级数（自然音阶）；变化音带 # / b
_SCALE = {0: "1", 2: "2", 4: "3", 5: "4", 7: "5", 9: "6", 11: "7"}
_ACC = {1: "#1", 3: "#2", 6: "#4", 8: "#5", 10: "#6"}

_SRC_LABEL = {
    "vocals": "从人声轨（vocals）提取",
    "piano": "没检测到清晰人声，暂用钢琴轨近似（仅供参考）",
    "other": "没检测到清晰人声，暂用其他轨近似（仅供参考）",
    "guitar": "没检测到清晰人声，暂用吉他轨近似（仅供参考）",
    "none": "没有可用的人声/旋律轨",
}


def key_to_tonic_pc(key_name):
    """把 'A minor' 这类调性转成简谱 1 的基准音级：大调用主音，小调用关系大调主音。"""
    if not key_name:
        return 0
    parts = str(key_name).split()
    pc = NOTE_NAMES.index(parts[0]) if parts and parts[0] in NOTE_NAMES else 0
    if len(parts) > 1 and parts[1].lower().startswith("min"):
        pc = (pc + 3) % 12
    return pc


def jianpu(midi, tonic_pc):
    """返回 (简谱级数字符串, 相对八度)；八度以 tonic_pc 落在第 4 组（60）为基准。"""
    m = int(round(midi))
    rel = (m - tonic_pc) % 12
    deg = _SCALE.get(rel) or _ACC.get(rel, str(rel))
    octave = (m - (60 + tonic_pc)) // 12
    return deg, int(octave)


def _stem_rms(path):
    try:
        import soundfile as sf
        x, sr = sf.read(str(path), dtype="float32", always_2d=False)
        if x.ndim > 1:
            x = x.mean(axis=1)
        if x.size == 0:
            return 0.0
        return float(np.sqrt(np.mean(x * x) + 1e-12))
    except Exception:
        return 0.0


def _pick_source(stems_dir):
    """挑主旋律源：人声够响就用人声，否则退到 piano/other/guitar 里最强的一轨。"""
    cands = ["vocals", "piano", "other", "guitar"]
    rms = {}
    for n in cands:
        p = Path(stems_dir) / f"{n}.wav"
        if p.exists():
            rms[n] = _stem_rms(p)
    if not rms:
        return "none", rms
    top = max(rms.values())
    if top <= 1e-5:
        return "none", rms
    v = rms.get("vocals", 0.0)
    if v >= 0.20 * top:
        return "vocals", rms
    # 器乐歌：在非人声轨里挑最强的一轨，按 人声标记 > 钢琴/其他 > 吉他 的偏好来
    for n in ["piano", "other", "guitar"]:
        if rms.get(n, 0.0) >= 0.5 * top:
            return n, rms
    return "none", rms


def _median_nan(m, win=5):
    """滑窗中值滤波（忽略 nan），去颤音造成的半音边界抖动。"""
    n = len(m)
    out = m.copy()
    h = win // 2
    for i in range(n):
        seg = m[max(0, i - h):min(n, i + h + 1)]
        seg = seg[np.isfinite(seg)]
        out[i] = np.median(seg) if seg.size else np.nan
    return out


def _stabilize(m, hold=3):
    """音高滞回：新音高要连续 hold 帧（约 35ms）才切过去，防止颤音把长音切碎。"""
    out = m.copy()
    cur = None
    pending = None
    plen = 0
    for i in range(len(m)):
        v = m[i]
        if not np.isfinite(v):
            out[i] = np.nan
            pending, plen = None, 0
            continue
        if cur is None:
            cur = v
            out[i] = v
            continue
        if abs(v - cur) < 0.5:
            out[i] = cur
            pending, plen = None, 0
        else:
            if pending is not None and abs(v - pending) < 0.5:
                plen += 1
            else:
                pending, plen = v, 1
            if plen >= hold:
                cur = pending
                out[i] = v
                pending, plen = None, 0
            else:
                out[i] = cur
    return out


def _fill_gaps(m, max_gap=5):
    """短断音（<= max_gap 帧约 58ms）且前后同一音高 → 连起来，避免长音被气口切碎。"""
    m = m.copy()
    n = len(m)
    i = 0
    while i < n:
        if np.isfinite(m[i]):
            i += 1
            continue
        j = i
        while j < n and not np.isfinite(m[j]):
            j += 1
        if i > 0 and j < n and (j - i) <= max_gap and abs(m[i - 1] - m[j]) < 0.5:
            m[i:j] = m[i - 1]
        i = j
    return m


def _runs_to_notes(m, times, hop_s, min_dur=0.07):
    notes = []
    n = len(m)
    i = 0
    while i < n:
        if not np.isfinite(m[i]):
            i += 1
            continue
        j = i
        while j + 1 < n and np.isfinite(m[j + 1]) and abs(m[j + 1] - m[i]) < 0.5:
            j += 1
        dur = (j - i + 1) * hop_s
        if dur >= min_dur:
            seg = m[i:j + 1]
            notes.append({
                "start": max(0.0, float(times[i] - hop_s * 0.5)),
                "end": float(times[j] + hop_s * 0.5),
                "midi": int(round(float(np.median(seg)))),
            })
        i = j + 1
    return notes


def _fix_octave_jumps(notes):
    """pyin 偶发的八度误判：很短、且跟前后音都差整八度 / 前后同音，就折回去。"""
    for k in range(1, len(notes) - 1):
        cur, prev, nxt = notes[k], notes[k - 1], notes[k + 1]
        if (cur["end"] - cur["start"]) > 0.22:
            continue
        if abs(cur["midi"] - prev["midi"]) == 12 and prev["midi"] == nxt["midi"]:
            cur["midi"] = prev["midi"]
    return notes


def _clean_chromatic_slides(notes, tonic_pc):
    """很短（<0.13s）的变化音如果紧挨着相差半音的自然音阶音，多半是滑音/颤音毛刺：并到相邻音里。"""
    scale_pcs = {(tonic_pc + x) % 12 for x in (0, 2, 4, 5, 7, 9, 11)}
    out = []
    for i, n in enumerate(notes):
        pc = n["midi"] % 12
        if pc in scale_pcs or (n["end"] - n["start"]) >= 0.13:
            out.append(n)
            continue
        if out and (out[-1]["midi"] % 12) in scale_pcs and abs(out[-1]["midi"] - n["midi"]) == 1:
            out[-1]["end"] = max(out[-1]["end"], n["end"])
            continue
        if i + 1 < len(notes):
            nxt = notes[i + 1]
            if (nxt["midi"] % 12) in scale_pcs and abs(nxt["midi"] - n["midi"]) == 1:
                nxt["start"] = min(nxt["start"], n["start"])
                continue
        out.append(n)
    return out


def _quantize(notes, beats, bars, bpm, dedupe=True):
    beats = np.asarray(beats or [], dtype=float)
    bars = list(bars or [])
    spb = 60.0 / (bpm or 100.0)

    def beat_pos(t):
        if beats.size == 0:
            return t / spb
        if t <= beats[0]:
            return 0.0
        if t >= beats[-1]:
            step = max(1e-3, float(beats[-1] - beats[-2])) if beats.size > 1 else spb
            return float(beats.size - 1) + (t - beats[-1]) / step
        i = int(np.searchsorted(beats, t, side="right") - 1)
        i = min(max(i, 0), beats.size - 2)
        return float(i) + (t - beats[i]) / max(1e-3, float(beats[i + 1] - beats[i]))

    out = []
    for nt in notes:
        s, e = nt["start"], nt["end"]
        qs = round(beat_pos(s) * 4) / 4.0
        qe = round(beat_pos(e) * 4) / 4.0
        if qe <= qs:
            qe = qs + 0.25
        bar = None
        for b in bars:
            if b["start"] <= s < b["end"]:
                bar = b
                break
        if bar is None and bars:
            bar = bars[-1] if s >= bars[-1]["end"] else bars[0]
        bstart_q = beat_pos(bar["start"]) if bar else 0.0
        out.append({
            "start": round(float(s), 3),
            "end": round(float(e), 3),
            "midi": int(nt["midi"]),
            "dur": round(float(e - s), 3),
            "qstart": round(float(qs), 2),
            "qend": round(float(qe), 2),
            "qdur": round(float(qe - qs), 2),
            "bar": int(bar["bar"]) if bar else 0,
            "beat": round(float(qs - bstart_q), 2),
        })
        if "suggested_string" in nt:
            out[-1].update(suggested_string=nt["suggested_string"], suggested_fret=nt["suggested_fret"])
    out.sort(key=lambda x: (x["start"], x["midi"]))
    if not dedupe:
        return out
    # 同一个十六分格子里撞了多个音（花腔/滑音量化后堆在一起）：留时长最长的那个，避免简谱一行挤出十几个音
    by_slot = {}
    for n in out:
        key = (n["bar"], n["qstart"])
        old = by_slot.get(key)
        if old is None or (n["qend"] - n["qstart"], n["qdur"]) > (old["qend"] - old["qstart"], old["qdur"]):
            by_slot[key] = n
    out = sorted(by_slot.values(), key=lambda x: (x["start"], x["midi"]))
    return out


def extract_vocal_melody(song_dir, analysis, title=None, write=True):
    """提取整首歌的主旋律并写 melody.json；返回同内容 dict。失败也返回带 error 字段的结果。"""
    song_dir = Path(song_dir)
    stems_dir = song_dir / "stems"
    t0 = time.time()
    src, rms = _pick_source(stems_dir)
    res = {
        "title": title or analysis.get("title") or song_dir.name,
        "source": src,
        "source_label": _SRC_LABEL.get(src, src),
        "engine": "librosa.pyin（f0 65–1046Hz，22.05kHz 单声道）",
        "key": analysis.get("key"),
        "bpm": analysis.get("bpm"),
        "stem_rms": {k: round(v, 5) for k, v in rms.items()},
        "n_notes": 0,
        "voiced_ratio": 0.0,
        "notes": [],
        "elapsed": 0.0,
        "extracted_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    if src == "none":
        res["elapsed"] = round(time.time() - t0, 1)
        if write:
            _write(song_dir / "melody.json", res)
        return res
    try:
        import librosa
        p = stems_dir / f"{src}.wav"
        y, _ = librosa.load(str(p), sr=SR, mono=True)
        hop_s = HOP / float(SR)
        f0, voiced, vprob = librosa.pyin(
            y, fmin=FMIN, fmax=FMAX, sr=SR, frame_length=2048, hop_length=HOP,
            fill_na=np.nan, center=True,
        )
        times = np.arange(f0.shape[0]) * hop_s
        midi = 69.0 + 12.0 * np.log2(f0 / 440.0)
        midi[~np.isfinite(midi)] = np.nan
        valid = np.isfinite(midi)
        res["voiced_ratio"] = round(float(np.mean(valid)), 3)
        m = np.where(valid, np.round(midi), np.nan)
        m = _median_nan(m, 5)
        m = _stabilize(m, 3)
        m = _fill_gaps(m, 5)
        raw = _runs_to_notes(m, times, hop_s, min_dur=0.07)
        raw = _fix_octave_jumps(raw)
        tonic = key_to_tonic_pc(analysis.get("key"))
        raw = _clean_chromatic_slides(raw, tonic)
        notes = _quantize(raw, analysis.get("beats"), analysis.get("bars"), analysis.get("bpm"))
        for n in notes:
            n["name"] = NOTE_NAMES[n["midi"] % 12] + str(n["midi"] // 12 - 1)
            deg, octv = jianpu(n["midi"], tonic)
            n["deg"] = deg
            n["octave"] = octv
        res["jianpu_1"] = NOTE_NAMES[tonic]
        res["notes"] = notes
        res["n_notes"] = len(notes)
    except Exception as e:  # 主旋律只是附加信息，失败不能拖垮整首分析
        res["error"] = f"{type(e).__name__}: {e}"
    res["elapsed"] = round(time.time() - t0, 1)
    if write:
        _write(song_dir / "melody.json", res)
    return res


def extract_song(song_dir, analysis, title=None, write=True):
    """吉他页统一用吉他音轨，人声旋律仍可离线单独评测。"""
    import librosa
    from guitar_lead import annotate_techniques, transcribe

    song_dir = Path(song_dir)
    guitar = song_dir / "stems" / "guitar.wav"
    source = guitar if guitar.is_file() else song_dir / "original.wav"
    separated = source == guitar
    bpm = analysis.get("bpm")
    tonic = key_to_tonic_pc(analysis.get("key"))
    started = time.monotonic()
    result = {
        "title": title or analysis.get("title") or song_dir.name,
        "source": "guitar" if separated else "original",
        "source_label": "吉他总轨 · FretFlow" if separated else "原声 · FretFlow",
        "engine": "Basic Pitch + FretFlow",
        "key": analysis.get("key"),
        "bpm": bpm,
        "jianpu_1": NOTE_NAMES[tonic],
        "notes": [],
        "technique_version": TECHNIQUE_VERSION,
    }
    try:
        audio, _ = librosa.load(str(source), sr=SR, mono=True)
        # 小节速度修正为半速时，快一倍的网格仍有助于保留相邻的起音。
        raw = transcribe(audio, analysis.get("lead_resolution_bpm") or bpm)
        notes = _quantize(raw, analysis.get("beats"), analysis.get("bars"), bpm, dedupe=False)
        annotate_techniques(notes,audio)
        for note in notes:
            midi = note["midi"]
            note["name"] = NOTE_NAMES[midi % 12] + str(midi // 12 - 1)
            note["deg"], note["octave"] = jianpu(midi, tonic)
        result["notes"] = notes
    except Exception as error:
        result["error"] = f"吉他识别失败：{type(error).__name__}: {error}"
    result["n_notes"] = len(result["notes"])
    result["elapsed"] = round(time.monotonic()-started, 1)
    if write and "error" not in result:
        _write(song_dir / "melody.json", result)
    return result


def upgrade_techniques(song_dir, result):
    """旧谱只补技法，不重新排音符，原下标仍可用于用户编辑。"""
    if result.get("technique_version")==TECHNIQUE_VERSION:
        return result
    from guitar_lead import annotate_techniques
    import librosa
    source = song_dir/"stems"/"guitar.wav" if result.get("source")=="guitar" else song_dir/"original.wav"
    if not source.is_file():
        return result
    audio,_ = librosa.load(str(source),sr=SR,mono=True)
    annotate_techniques(result.get("notes",[]),audio)
    result["technique_version"] = TECHNIQUE_VERSION
    _write(song_dir/"melody.json",result)
    return result


def _write(path, obj):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    for attempt in range(12):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.05 * (attempt + 1))
    tmp.replace(path)


def melody_to_midi(mel):
    """把 melody.json 里的音符转成标准 MIDI 文件字节（大乐器：长笛音色，方便听旋律）。"""
    import pretty_midi
    pm = pretty_midi.PrettyMIDI(initial_tempo=float(mel.get("bpm") or 100.0))
    inst = pretty_midi.Instrument(program=73, name="Melody")
    for n in mel.get("notes") or []:
        s = float(n["start"])
        e = max(float(n["end"]), s + 0.06)
        if e - s > 2.5:
            e = s + 2.5
        inst.notes.append(pretty_midi.Note(velocity=95, pitch=int(n["midi"]), start=s, end=e))
    pm.instruments.append(inst)
    buf = io.BytesIO()
    pm.write(buf)
    return buf.getvalue()
