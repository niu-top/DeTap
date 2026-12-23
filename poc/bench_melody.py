# -*- coding: utf-8 -*-
"""主旋律提取正确率基准：用带颤音/滑音/气声/伴奏铺底的合成人声旋律，对照已知音符算准确率。"""
import sys
from pathlib import Path
import math
import numpy as np

APP = str(Path(__file__).resolve().parent.parent / 'app')
sys.path.insert(0, APP)
import melody as M

SR = 22050
HOP = 256


def synth_signal(notes, bpm=90.0, pad=True, vib=0.28, seed=7):
    rng = np.random.default_rng(seed)
    spb = 60.0 / bpm
    total = max(n[1] for n in notes) + 1.0
    N = int(total * SR)
    y = np.zeros(N, dtype=np.float64)
    # 单旋律人声感合成：基频+多个泛音、颤音、滑音、起音噪声
    for (midi, st, dur) in notes:
        i0, i1 = int(st * SR), int((st + dur) * SR)
        n = i1 - i0
        t = np.arange(n) / SR
        # 从上一个音滑过来（前 45ms）
        f0 = np.full(n, 440.0 * 2 ** ((midi - 69) / 12))
        gl = min(n, int(0.045 * SR))
        if gl > 1:
            f0[:gl] *= np.linspace(2 ** (-1 / 12), 1.0, gl)
        # 颤音：延迟 0.12s 起，±vib 半音，5.6Hz
        vt = np.clip((t - 0.12) / 0.2, 0, 1)
        f0 *= 2 ** ((vib / 12) * vt * np.sin(2 * np.pi * 5.6 * t))
        ph = 2 * np.pi * np.cumsum(f0) / SR
        sig = np.zeros(n)
        for h, amp in ((1, 1.0), (2, 0.45), (3, 0.28), (4, 0.16), (5, 0.09)):
            sig += amp * np.sin(h * ph + h * 0.3)
        # 包络
        env = np.ones(n)
        a = min(n, int(0.03 * SR))
        r = min(n, int(0.05 * SR))
        env[:a] = np.linspace(0, 1, a)
        env[-r:] = np.linspace(1, 0, r)
        sig *= env * 0.22
        y[i0:i1] += sig
    # 气声噪声（低电平）
    y += rng.normal(0, 0.003, N)
    # 伴奏铺底（三和弦垫底，低电平，考抗干扰）
    if pad:
        for (root, st, dur) in ((57, 0.0, total), (60, 0.0, total), (64, 0.0, total)):
            pass
        pad_sig = np.zeros(N)
        for pc in (48, 52, 55, 57, 60, 64):
            f = 440.0 * 2 ** ((pc - 69) / 12)
            pad_sig += 0.02 * np.sin(2 * np.pi * f * np.arange(N) / SR + pc)
        y += pad_sig
    y = y / max(1e-9, np.max(np.abs(y))) * 0.6
    return y.astype(np.float32), total


def build_gt(bpm=90.0):
    """构造 48 个音、A 小调/ C 大调常用音域（D4–E5）的旋律，节奏含八分/四分/二分。"""
    seq = [
        62, 64, 65, 67, 69, 67, 65, 64,
        62, 65, 69, 72, 71, 69, 67, 69,
        65, 67, 69, 71, 72, 74, 72, 71,
        69, 67, 65, 64, 62, 60, 62, 64,
        64, 67, 69, 72, 69, 67, 64, 62,
        69, 71, 72, 74, 76, 74, 72, 69,
    ]
    dur_pattern = [0.5, 0.5, 1.0, 1.0, 0.5, 0.5, 0.5, 0.5] * 6
    spb = 60.0 / bpm
    notes, t = [], 0.25
    for m, d in zip(seq, dur_pattern):
        dur = d * spb * 0.92
        notes.append((m, t, dur))
        t += d * spb
    return notes, t


def run_case(notes, bpm, label, **kw):
    y, total = synth_signal(notes, bpm=bpm, **kw)
    f0, voiced, vprob = __import__("librosa").pyin(y, fmin=M.FMIN, fmax=M.FMAX, sr=SR, frame_length=2048, hop_length=HOP, fill_na=np.nan)
    times = np.arange(f0.shape[0]) * (HOP / SR)
    midi = 69.0 + 12.0 * np.log2(f0 / 440.0)
    midi[~np.isfinite(midi)] = np.nan
    m = np.where(np.isfinite(midi), np.round(midi), np.nan)
    m = M._median_nan(m, 5)
    m = M._stabilize(m, 3)
    m = M._fill_gaps(m, 5)
    raw = M._runs_to_notes(m, times, HOP / SR, min_dur=0.07)
    raw = M._fix_octave_jumps(raw)
    # 评估：按时间匹配 GT（重叠超过 50% 或起点差 < 80ms）
    used = set()
    ok = 0
    wrong_pitch = []
    for gmid, gs, gd in notes:
        ge = gs + gd
        best = None
        for i, r in enumerate(raw):
            if i in used:
                continue
            ov = min(ge, r["end"]) - max(gs, r["start"])
            if ov > 0.5 * min(gd, r["end"] - r["start"]) and abs(r["start"] - gs) < 0.12:
                if best is None or abs(r["start"] - gs) < abs(raw[best]["start"] - gs):
                    best = i
        if best is not None:
            used.add(best)
            if raw[best]["midi"] == gmid:
                ok += 1
            else:
                wrong_pitch.append((gmid, raw[best]["midi"]))
    extra = len(raw) - len(used)
    acc = ok / len(notes) * 100
    print(f"[{label}] GT音符 {len(notes)}，命中同音高 {ok}（{acc:.1f}%），音高错 {len(wrong_pitch)}，多余音符 {extra}，总检出 {len(raw)}")
    if wrong_pitch[:5]:
        print("   错例:", wrong_pitch[:5])
    return acc, ok, len(notes), len(wrong_pitch), extra


if __name__ == "__main__":
    gt, end = build_gt(90.0)
    # 基准1：干净人声感（轻颤音、无伴奏）
    run_case(gt, 90.0, "合成人声·有颤音滑音·无伴奏", pad=False)
    # 基准2：加伴奏铺底+气声
    run_case(gt, 90.0, "合成人声·颤音滑音·带伴奏铺底", pad=True)
    # 基准3：大颤音
    run_case(gt, 90.0, "合成人声·大颤音(±0.45半音)·带伴奏", pad=True, vib=0.45)
