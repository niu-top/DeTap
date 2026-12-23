# -*- coding: utf-8 -*-
r"""
验证版 v2 分析管线（T0：拍号/节拍/BPM + 调性 + 小节级和弦）
  音频 -> (复用 Demucs 分轨) -> CREMA 神经和弦模型（170 类逐帧概率）
       -> beat_this final0 节拍/重拍 -> 小节网格
       -> 每小节聚合概率 + 调性先验 + Viterbi -> 小节和弦
输出：poc/out_v2/<id>.json（含 BPM、拍号、调性、逐小节和弦、置信度、和弦段）

用法：
  poc\.venv\Scripts\python.exe poc\analyze.py --audio poc\data\raw\BV1Ua4y1v7gF.wav --id BV1Ua4y1v7gF
"""
import argparse
import json
import math
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent
OUT_DIR = ROOT / "out_v2"

NOTE = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
QUAL = ["7", "aug", "dim", "dim7", "hdim7", "maj", "maj6", "maj7", "min", "min6", "min7", "minmaj7", "sus2", "sus4"]
CREMA_LABELS = sorted([f"{r}:{q}" for r in NOTE for q in QUAL] + ["N", "X"])

MAJ_QUAL = {"maj", "maj6", "maj7", "7", "aug", "sus2", "sus4"}
MIN_QUAL = {"min", "min6", "min7", "minmaj7", "dim", "dim7", "hdim7"}


def crema_to_25():
    """把 CREMA 170 类概率映射到 24 个大小三和弦 + N（26 列）。"""
    idx_map = []
    for lab in CREMA_LABELS:
        if lab == "N":
            idx_map.append((24, 1.0))
        elif lab == "X":
            continue
        else:
            root, q = lab.split(":")
            r = NOTE.index(root)
            if q in MAJ_QUAL:
                idx_map.append((r, 1.0))
            elif q in MIN_QUAL:
                idx_map.append((12 + r, 1.0))
    return idx_map


IDX_MAP = crema_to_25()
STATE_NAMES = [f"{n}" for n in NOTE] + [f"{n}m" for n in NOTE] + ["N"]


def simplify_26(probs170):
    out = np.zeros((probs170.shape[0], 25), dtype=np.float32)
    for src, (dst, _) in enumerate(IDX_MAP):
        out[:, dst] += probs170[:, src]
    return out


# ---------------- CREMA 推理 ----------------
_sess = None


def crema_probs(y44100, chunk_sec=45.0):
    """返回 (hop_sec, (T,170) 概率)。按块推理后拼接。"""
    global _sess
    import onnxruntime as ort
    if _sess is None:
        _sess = ort.InferenceSession(str(ROOT / "models" / "crema_chords.onnx"), providers=["CPUExecutionProvider"])
    sr = 44100
    hop = 4096
    y = np.ascontiguousarray(y44100.astype(np.float32))
    n_chunk = max(1, int(chunk_sec * sr / hop)) * hop  # 必须是 4096 的整数倍，保证拼接后帧时间对齐
    outs = []
    for s in range(0, len(y), n_chunk):
        seg = y[s: s + n_chunk]
        if len(seg) < hop:
            break
        tag = _sess.run(["chord_tag"], {"audio": seg[None, :]})[0]
        outs.append(tag.astype(np.float32))
    return hop / sr, np.concatenate(outs, axis=0)


def load_stem_mix(stems_dir: Path, names=("guitar", "piano", "other", "bass"), sr=44100):
    import librosa
    ys = None
    for name in names:
        p = stems_dir / f"{name}.wav"
        if p.exists():
            y, _ = librosa.load(str(p), sr=sr, mono=True)
            if ys is None:
                ys = np.zeros_like(y)
            n = min(len(ys), len(y))
            ys[:n] += y[:n]
    return ys


# ---------------- 节拍 / 小节 ----------------
def track_beats(audio_path: str, device="cuda", model="final0"):
    from beat_this.inference import File2Beats
    f2b = File2Beats(checkpoint_path=model, device=device, dbn=False)
    beats, downbeats = f2b(str(audio_path))
    return np.asarray(beats, dtype=float), np.asarray(downbeats, dtype=float)


def tempo_meter(beats, downbeats, duration):
    ibi = np.diff(beats)
    ibi = ibi[(ibi > 0.2) & (ibi < 2.0)]
    bpm = float(60.0 / np.median(ibi)) if len(ibi) else 0.0
    counts = []
    if len(downbeats) >= 2:
        idx = np.searchsorted(beats, downbeats)
        idx = np.clip(idx, 0, len(beats) - 1)
        counts = np.diff(idx).tolist()
    num = 4
    if counts:
        vals, cnt = np.unique(counts, return_counts=True)
        num = int(vals[np.argmax(cnt)])
    # 把 2/4 半速情况归并到 4/4（BPM<80 且每小节 2 拍 → 实际多半是 4/4 的一拍两拍）
    if num == 2 and bpm < 90:
        num = 4
        bpm = bpm * 2.0
    meter = f"{num}/4"
    return round(bpm, 1), meter, num


def make_bars(downbeats, duration, beats_per_bar):
    """把重拍整理成均匀小节网格：
    - 只保留重拍间隔合理（>=0.55 个小节长）的点，过滤毛刺重拍；
    - 若相邻重拍间隔约等于 k 个小节长（beat_this 偶尔漏掉中间的重拍），按 k 均分补齐。
    返回 [(start, end, bar_no)]，从第一个重拍开始，最后一小节到音频末尾。"""
    db = sorted(float(x) for x in downbeats if 0 <= x < duration)
    if len(db) < 2:
        return [(db[0], duration, 1)] if db else []
    gaps = np.diff(db)
    # 只拿"看起来像 1 小节"的间隔估计小节长：取中位数
    bar_len = float(np.median(gaps))
    if bar_len <= 0.2:
        bar_len = duration / max(1, len(db) - 1)
    # 过滤毛刺：离前一个保留点太近的丢掉
    kept = [db[0]]
    for x in db[1:]:
        if x - kept[-1] >= 0.55 * bar_len:
            kept.append(x)
    # 按 k 倍小节长补齐漏掉的重拍
    bounds = [kept[0]]
    for a, b in zip(kept[:-1], kept[1:]):
        gap = b - a
        n = max(1, int(round(gap / bar_len)))
        for k in range(1, n + 1):
            bounds.append(a + gap * k / n)
    bars = []
    for i, s in enumerate(bounds):
        e = bounds[i + 1] if i + 1 < len(bounds) else duration
        if e - s < 0.15:
            continue
        bars.append((s, e, len(bars) + 1))
    return bars


# ---------------- 调性 ----------------
def estimate_key(state_probs, bars):
    """根据逐小节 26 类和弦概率，给 24 个调打分（调内和弦加权占比）。"""
    # 汇总每个和弦类别的总概率质量
    mass = state_probs[:, :24].sum(axis=0)
    mass = mass / (mass.sum() + 1e-9)
    major_deg = {0: 1.0, 2: 0.8, 4: 0.8, 5: 1.0, 7: 0.9, 9: 0.9, 11: 0.3,
                 10: 0.2, 8: 0.15, 3: 0.1, 1: 0.05}
    minor_deg = {0: 1.0, 3: 0.85, 5: 0.95, 7: 0.85, 10: 0.85, 8: 0.9, 2: 0.45,
                 11: 0.2, 1: 0.15, 9: 0.1, 4: 0.1}
    scores = {}
    for k in range(12):
        s_maj = 0.0
        s_min = 0.0
        for off, w in major_deg.items():
            r = (k + off) % 12
            # 大调里该音级倾向的三和弦：ii/iii/vi 为小三，其余大三
            if off in (2, 4, 9):
                s_maj += w * (mass[12 + r] + 0.3 * mass[r])
            else:
                s_maj += w * (mass[r] + 0.3 * mass[12 + r])
        for off, w in minor_deg.items():
            r = (k + off) % 12
            # 小调里该音级倾向的三和弦：i/iv/v 为小三，III/V/VI/VII 为大三
            if off in (0, 5, 7):
                s_min += w * (mass[12 + r] + 0.35 * mass[r])
            else:
                s_min += w * (mass[r] + 0.35 * mass[12 + r])
        scores[f"{NOTE[k]} major"] = float(s_maj)
        scores[f"{NOTE[k]} minor"] = float(s_min)
    ranked = sorted(scores.items(), key=lambda kv: -kv[1])
    return ranked[0][0], ranked[:3], scores


def key_chord_prior(key_name, strength=0.25):
    """返回长度 26 的先验权重（1.0 = 调内常用，<1 = 调外较少见）。"""
    root, mode = key_name.split()
    k = NOTE.index(root)
    w = np.ones(25, dtype=np.float32)
    if mode == "major":
        major = {0: 1.0, 5: 1.0, 7: 1.0, 9: 0.95, 2: 0.9, 4: 0.8}
        minor = {9: 1.0, 2: 0.95, 4: 0.9, 11: 0.35}
        borrow = {10: 0.35, 8: 0.4, 3: 0.35, 1: 0.3}
    else:
        minor = {0: 1.0, 5: 1.0, 7: 0.95, 2: 0.9, 4: 0.85}
        major = {3: 1.0, 10: 1.0, 8: 0.95, 7: 0.9, 0: 0.5}
        borrow = {5: 0.9, 11: 0.35, 1: 0.35, 6: 0.4}
    # 调内：major 表作用在大三和弦列，minor 表作用在小三和弦列
    for off, v in major.items():
        w[(k + off) % 12] = v
    for off, v in minor.items():
        w[12 + (k + off) % 12] = v
    for off, v in borrow.items():
        r = (k + off) % 12
        w[r] = min(w[r], max(v, 0.4))
    w[24] = 0.8  # N
    # strength 控制先验强弱：log(w) * strength
    return np.log(w + 1e-6) * (strength * 4.0)


# ---------------- 小节和弦（Viterbi） ----------------
def viterbi_bars(log_emit, p_stay=0.5):
    S, T = log_emit.shape
    switch = (1.0 - p_stay) / max(1, S - 1)
    lt = np.full((S, S), math.log(switch + 1e-12), dtype=np.float64)
    np.fill_diagonal(lt, math.log(p_stay))
    dp = np.zeros((S, T))
    back = np.zeros((S, T), dtype=int)
    dp[:, 0] = log_emit[:, 0]
    for t in range(1, T):
        cand = dp[:, t - 1][:, None] + lt
        back[:, t] = np.argmax(cand, axis=0)
        dp[:, t] = cand[back[:, t], np.arange(S)] + log_emit[:, t]
    path = np.zeros(T, dtype=int)
    path[-1] = int(np.argmax(dp[:, -1]))
    for t in range(T - 1, 0, -1):
        path[t - 1] = back[path[t], t]
    return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--audio", required=True)
    ap.add_argument("--id", default=None)
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--beat-model", default="final0")
    ap.add_argument("--source", default="nonvocal", choices=["nonvocal", "mix", "guitar"])
    ap.add_argument("--smooth", action="store_true", help="启用调性先验+Viterbi 平滑（默认关闭，直接取每小节概率最大）")
    ap.add_argument("--prior", type=float, default=0.15)
    ap.add_argument("--p-stay", type=float, default=0.06)
    args = ap.parse_args()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    audio = Path(args.audio).resolve()
    song_id = args.id or audio.stem
    stems_dir = ROOT / "out" / "stems" / "htdemucs_6s" / song_id

    import librosa
    t0 = time.time()
    mix, _ = librosa.load(str(audio), sr=44100, mono=True)
    duration = len(mix) / 44100.0
    if args.source == "mix" or not stems_dir.exists():
        y_chord = mix
    elif args.source == "guitar":
        y_chord = librosa.load(str(stems_dir / "guitar.wav"), sr=44100, mono=True)[0]
    else:
        y_chord = load_stem_mix(stems_dir)

    hop_s, probs170 = crema_probs(y_chord)
    probs26 = simplify_26(probs170)
    n_frames = probs26.shape[0]

    beats, downbeats = track_beats(str(audio), args.device, args.beat_model)
    bpm, meter, beats_per_bar = tempo_meter(beats, downbeats, duration)
    bars = make_bars(downbeats, duration, beats_per_bar)

    # 每小节聚合 CREMA 概率（平均）
    frame_times = (np.arange(n_frames) + 0.5) * hop_s
    bar_probs = []
    for (s, e, no) in bars:
        # 用每小节中间 70% 的帧，避开换和弦瞬间的混音过渡
        margin = 0.15 * (e - s)
        mask = (frame_times >= s + margin) & (frame_times < e - margin)
        if not mask.any():
            mask = (frame_times >= s) & (frame_times < e)
        if not mask.any():
            j = int(np.clip(np.searchsorted(frame_times, 0.5 * (s + e)), 0, n_frames - 1))
            p = probs26[j]
        else:
            p = probs26[mask].mean(axis=0)
        p = p / (p.sum() + 1e-9)
        bar_probs.append(p)
    bar_probs = np.array(bar_probs)

    # 调性：先用小节概率
    key_name, key_top3, key_scores = estimate_key(bar_probs, bars)
    key_conf = float(key_top3[0][1] - key_top3[1][1])

    # 最终小节和弦：直接取每小节聚合概率的最大值（CREMA 逐帧概率已经很稳；
    # 之前试过调性先验 + Viterbi，反而会把只占 1 小节的 Em 抹成 G，所以默认不用）。
    if args.smooth:
        prior = key_chord_prior(key_name, args.prior)
        log_emit = np.log(bar_probs.T + 1e-6).astype(np.float64) + prior[:, None]
        path = viterbi_bars(log_emit, p_stay=args.p_stay)
    else:
        path = bar_probs.argmax(axis=1)

    bar_rows = []
    for i, (s, e, no) in enumerate(bars):
        st = int(path[i])
        p = bar_probs[i]
        # 置信度：本小节该和弦的原始概率（未经先验）
        bar_rows.append({
            "bar": no,
            "start": round(float(s), 3),
            "end": round(float(e), 3),
            "chord": STATE_NAMES[st],
            "raw_prob": round(float(p[st]), 3),
            "raw_argmax": STATE_NAMES[int(p.argmax())],
            "raw_prob_argmax": round(float(p.max()), 3),
            "raw_top3": [[STATE_NAMES[j], round(float(p[j]), 3)] for j in np.argsort(-p)[:3]],
        })

    # 折叠成和弦段
    segs = []
    for r in bar_rows:
        if segs and segs[-1]["chord"] == r["chord"]:
            segs[-1]["end"] = r["end"]
            segs[-1]["bars"].append(r["bar"])
            segs[-1]["mean_prob"] = round(float(np.mean([x["raw_prob"] for x in bar_rows if x["bar"] in segs[-1]["bars"]])), 3)
        else:
            segs.append({"start": r["start"], "end": r["end"], "chord": r["chord"], "bars": [r["bar"]], "mean_prob": r["raw_prob"]})

    result = {
        "id": song_id,
        "audio": audio.name,
        "duration": round(duration, 2),
        "analyze_seconds": round(time.time() - t0, 1),
        "bpm": bpm,
        "meter": meter,
        "key": key_name,
        "key_top3": [[k, round(v, 3)] for k, v in key_top3],
        "key_conf": round(key_conf, 3),
        "chord_model": "CREMA-ONNX (170类, 折算大/小三和弦)",
        "beat_model": f"beat_this-{args.beat_model}",
        "chord_source": args.source,
        "n_bars": len(bars),
        "n_beats": int(len(beats)),
        "bars": bar_rows,
        "chord_segments": segs,
    }
    out = OUT_DIR / f"{song_id}.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    # 终端打印
    print(f"===== {song_id} =====")
    print(f"时长 {result['duration']}s | 分析耗时 {result['analyze_seconds']}s | BPM {bpm} | 拍号 {meter} | 调性 {key_name} (top3 {result['key_top3']})")
    print(f"小节数 {len(bars)}，和弦段数 {len(segs)}")
    seq = " | ".join(f"{r['bar']:>2}:{r['chord']}{'*' if r['raw_argmax'] != r['chord'] else ''}" for r in bar_rows)
    print("逐小节: " + seq)
    seg_txt = " -> ".join(f"{s['chord']}[{s['bars'][0]}-{s['bars'][-1]}]" for s in segs)
    print("和弦段: " + seg_txt)
    print(f"输出: {out}")


if __name__ == "__main__":
    main()
