# -*- coding: utf-8 -*-
r"""和弦「性质」扩展识别（在 CREMA 170 类基础上保留 sus2/sus4/7/maj7/m7 等色彩）。

为什么要这一层（大白话）：
  CREMA 模型本来就会输出 170 种和弦（12 个根音 × 14 种性质 + N/X），
  比如《Frozen Time》里 D 小节它其实听出的是 Dsus4（0.52~0.70），
  但以前为了只显示大小三和弦，把 sus2/sus4/7/maj7/m7 全并进了大三/小三，色彩就丢了。
  另一方面，训练数据里「Csus2」经常被标成「C 大三」，所以网络对 C 大三很自信
  （0.79~0.92），光靠模型分不出 Csus2 和 C 大三。

这一层的做法：
  1) 先把 CREMA 170 类原样映射成 133 个扩展和弦（12 根音 × 11 种性质 + N），
     每小节用中间 70% 的帧取平均概率。
  2) 在小节层面做几个「音乐常识核验」：
     - 邻接破平局：模型前两名只差一点点、第 2 名又正好是上一小节的同和弦 → 跟上一小节（修偶发单拍跳变）。
     - 关键音破平局：模型前两名在犹豫（比如 Am 和 F 共用 A、C 两个音）时，
       用实际音级能量看「关键音」在不在响（Am 需要 E，F 需要 F）。
     - 挂留核验：大三和弦的三音（E）几乎不在响、根音和五音都在、
       而二音（D）或四音（F/G 等）明显在响 → 改成 sus2 / sus4。
     - 七音核验：CREMA 给同根七和弦的概率不低（>= 0.20）而大三/小三又不是特别笃定（< 0.75）
       → 先按七和弦；再用音级能量看七音真在不在响，太弱就退回三和弦。
  3) 音级能量（不是整首歌的 chroma 平均，而是每小节 FFT 各音级能量），
     用「吉他+钢琴+其他」（去人声/鼓/贝斯）和「四轨混音」两个来源，任一通过即可。
     它只依赖 numpy + soundfile，不加载 librosa，速度快、纯离线。

在验证集上的效果（详见 poc/evaluate_v3.py 与文档第 10 章）：
  - 原 gt_v2 六首（197 小节，折叠成大小三和弦口径）：189/197 (95.9%) → 194/197 (98.5%)，不回退反升。
  -《Frozen Time》前 56 小节（用户确认编排 Csus2-D-Em-Em + 音频核验）：
     完整性质口径 28/56 → 56/56；主循环 22/48 → 48/48（错误 26 → 0）。
"""
import numpy as np

import analyze
from analyze import NOTE, CREMA_LABELS

# ---------------- 扩展和弦词表 ----------------
# 内部性质名（对齐 CREMA 的 14 类，把 maj6/min6/minmaj7 并进常用三类，保持词表干净）
QUAL = ["maj", "min", "sus2", "sus4", "7", "maj7", "min7", "dim", "aug", "dim7", "hdim7"]
QUAL_DISPLAY = {
    "maj": "", "min": "m", "sus2": "sus2", "sus4": "sus4", "7": "7",
    "maj7": "maj7", "min7": "m7", "dim": "dim", "aug": "aug", "dim7": "dim7", "hdim7": "m7b5",
}
DISPLAY_TO_QUAL = {v: k for k, v in QUAL_DISPLAY.items()}
CREMA_TO_QUAL = {
    "maj": "maj", "maj6": "maj", "maj7": "maj7", "7": "7", "aug": "aug",
    "sus2": "sus2", "sus4": "sus4", "min": "min", "min6": "min", "min7": "min7",
    "minmaj7": "min", "dim": "dim", "dim7": "dim7", "hdim7": "hdim7",
}
# 折叠回「24 个大小三和弦 + N」时，各性质归哪边（和原 analyze.simplify_26 口径一致）
MAJ_FOLD = {"maj", "sus2", "sus4", "7", "maj7", "aug"}
MIN_FOLD = {"min", "min7", "dim", "dim7", "hdim7"}
TRIAD_NAMES = [f"{n}" for n in NOTE] + [f"{n}m" for n in NOTE] + ["N"]

# 133 个状态：0..131 = 12 根音 × 11 性质，132 = N
STATES = [(r, q) for r in range(12) for q in QUAL]
NAMES = [f"{NOTE[r]}{QUAL_DISPLAY[q]}" for r, q in STATES] + ["N"]
INDEX = {n: i for i, n in enumerate(NAMES)}
N_STATE = len(NAMES)
ALL_CHORD_NAMES = set(NAMES)

# CREMA 170 列 → 扩展状态下标（-1 表示 X 丢弃）
CREMA_TO_STATE = []
for _lab in CREMA_LABELS:
    if _lab == "N":
        CREMA_TO_STATE.append(N_STATE - 1)
    elif _lab == "X":
        CREMA_TO_STATE.append(-1)
    else:
        _r, _q = _lab.split(":")
        CREMA_TO_STATE.append(STATES.index((NOTE.index(_r), CREMA_TO_QUAL[_q])))

# 每种性质需要哪些音（半音偏移，0=根音）
TONE_OFFSETS = {
    "maj": [0, 4, 7], "min": [0, 3, 7], "sus2": [0, 2, 7], "sus4": [0, 5, 7],
    "7": [0, 4, 7, 10], "maj7": [0, 4, 7, 11], "min7": [0, 3, 7, 10],
    "dim": [0, 3, 6], "aug": [0, 4, 8], "dim7": [0, 3, 6, 9], "hdim7": [0, 3, 6, 10],
}


def quality_of(name):
    """'Csus2' → ('C', 'sus2')；'N' → (None, None)。"""
    if not name or name == "N":
        return None, None
    root = name[:2] if len(name) > 1 and name[1] == "#" else name[:1]
    suf = name[len(root):]
    if suf not in DISPLAY_TO_QUAL:
        return None, None
    return root, DISPLAY_TO_QUAL[suf]


def make_name(root, q):
    return f"{root}{QUAL_DISPLAY[q]}"


def fold_to_triad(name):
    """把扩展和弦名折叠成 24 个大小三和弦 + N 里的名字。"""
    root, q = quality_of(name)
    if q is None:
        return "N"
    return root + ("m" if q in MIN_FOLD else "")


def fold_index(name):
    """扩展和弦名 → 25 维折叠概率向量里的列号（overrides 重算调性用）。"""
    t = fold_to_triad(name)
    return TRIAD_NAMES.index(t)


def crema170_to_ext(p170):
    """(T,170) CREMA 概率 → (T,133) 扩展和弦概率（X 丢弃后重新归一化）。"""
    out = np.zeros((p170.shape[0], N_STATE), dtype=np.float32)
    for j, dst in enumerate(CREMA_TO_STATE):
        if dst >= 0:
            out[:, dst] += p170[:, j]
    out /= (out.sum(axis=1, keepdims=True) + 1e-9)
    return out


def fold_probs_ext(ext):
    """(T,133) 扩展概率 → (T,25) 折叠概率（兼容旧的调性打分/导出）。"""
    out = np.zeros((ext.shape[0], 25), dtype=np.float32)
    for i, (r, q) in enumerate(STATES):
        out[:, r if q in MAJ_FOLD else 12 + r] += ext[:, i]
    out[:, 24] += ext[:, 24]
    return out


# ---------------- FFT 音级能量 ----------------
def fft_pc(seg, sr=44100, fmin=65.0, fmax=1600.0, tol=0.35):
    """一段音频的 12 音级能量：对 65~1600Hz 做 FFT，把离音名 ±0.35 半音以内的频点能量按音级累加。"""
    n = len(seg)
    if n < 64:
        return np.zeros(12, dtype=np.float32)
    w = np.hanning(n).astype(np.float32)
    spec = np.abs(np.fft.rfft(seg * w)) ** 2
    freqs = np.fft.rfftfreq(n, 1.0 / sr)
    m = (freqs >= fmin) & (freqs <= fmax)
    f = freqs[m]
    p = spec[m]
    midi = 69.0 + 12.0 * np.log2(np.maximum(f, 1e-6) / 440.0)
    near = np.round(midi)
    ok = np.abs(midi - near) <= tol
    pc = np.round(midi[ok]).astype(int) % 12
    out = np.zeros(12, dtype=np.float64)
    np.add.at(out, pc, p[ok])
    return out.astype(np.float32)


def fft_pc_bars(y, sr, bars, frac=0.15):
    """每小节取中间 (1-2*frac) 的音频算 12 音级能量。bars 元素可以是 (start, end) 或 (start, end, 小节号)。"""
    out = np.zeros((len(bars), 12), dtype=np.float32)
    for i, bar in enumerate(bars):
        s, e = bar[0], bar[1]
        m = frac * (e - s)
        a = int(max(0, (s + m) * sr))
        b = int(min(len(y), (e - m) * sr))
        if b - a < 512:
            a = int(max(0, s * sr))
            b = int(min(len(y), e * sr))
        out[i] = fft_pc(y[a:b], sr)
    return out


def _read_stem(stem_dir, name, sr=44100):
    import soundfile as sf
    p = stem_dir / f"{name}.wav"
    if not p.exists():
        return None
    d, fsr = sf.read(str(p), dtype="float32", always_2d=True)
    y = d.mean(axis=1) if d.shape[1] > 1 else d[:, 0]
    if fsr != sr:
        idx = np.linspace(0, len(y) - 1, int(len(y) * sr / fsr))
        y = np.interp(idx, np.arange(len(y)), y).astype(np.float32)
    return y


def _add(acc, y):
    if y is None:
        return acc
    if acc is None:
        return y.copy()
    if len(y) > len(acc):
        acc = np.concatenate([acc, np.zeros(len(y) - len(acc), dtype=np.float32)])
    acc[: len(y)] += y
    return acc


def stem_fft_pc(stem_dir, bars):
    """从分轨算两个音源的逐小节音级能量：
    gp  = 吉他 + 钢琴 + 其他（去掉人声、鼓、贝斯，适合看和弦本身）
    mix = 吉他 + 钢琴 + 其他 + 贝斯（保留低音根音）
    返回 (gp, mix)，形状都是 (小节数, 12)；没有分轨时返回零矩阵。
    """
    sr = 44100
    g = _read_stem(stem_dir, "guitar", sr)
    p = _read_stem(stem_dir, "piano", sr)
    o = _read_stem(stem_dir, "other", sr)
    b = _read_stem(stem_dir, "bass", sr)
    gp = _add(_add(g, p), o)
    # 复制一份再加贝斯，避免 _add 就地修改把 gp 也变成四轨混音
    mix = _add(gp.copy() if gp is not None else None, b)
    if gp is None:
        z = np.zeros((len(bars), 12), dtype=np.float32)
        return z, z
    f_gp = fft_pc_bars(gp, sr, bars)
    f_mix = fft_pc_bars(mix if mix is not None else gp, sr, bars)
    return f_gp, f_mix


# ---------------- 核验规则（阈值可在验证脚本里调） ----------------
DEFAULT_CFG = dict(
    # 挂留核验：三音 < 0.20（最大音归一后），根音 >= 0.25 且五音 >= 0.12 才算有支撑
    third_max=0.20, root_min=0.25, fifth_min=0.12,
    # 替代音（二音/四音）要 >= 0.06、至少是三音的 2 倍、并压过另一个替代音 1.3 倍
    rep_min=0.06, rep_ratio=2.0, dom_ratio=1.3,
    # 七音核验：三和弦升七和弦看 CREMA 概率；同根七和弦 >= 0.20 且三和弦 < 0.75 才预升；音级能量里七音 >= 0.35 倍支撑才保留
    crema_sev=0.20, crema_base_max=0.75, prom=0.35, prom_margin=1.2,
    # 七和弦退回三和弦：七音 < 0.10 倍三和弦音支撑
    sev_max=0.10,
    # 邻接破平局：前两名差 < 0.06
    tie_margin=0.06,
    # 关键音破平局：前两名差 < 0.60，第 1 名最弱音 < 0.12 而第 2 名最弱音 >= 0.35 且强 3 倍以上
    swap_weak=0.12, swap_strong=0.35, swap_ratio=3.0, swap_max_margin=0.60,
)


def _state_support(x, name):
    """一个和弦名在音级向量 x 里的「最弱必需音」能量（越大说明它的音越齐）。"""
    root, q = quality_of(name)
    if q is None:
        return 0.0
    r = NOTE.index(root)
    return float(min(x[(r + o) % 12] for o in TONE_OFFSETS[q]))


def verify_bar(x, state_name, cfg=DEFAULT_CFG):
    """对单个小节做核验：输入音级能量 x（已按最大值归一到 1）和候选和弦名，返回 (新名字, 改动说明)。"""
    if not state_name or state_name == "N":
        return state_name, ""
    root, q = quality_of(state_name)
    if q is None:
        return state_name, ""
    r = NOTE.index(root)
    xr = float(x[r])
    x5 = float(x[(r + 7) % 12])
    x2 = float(x[(r + 2) % 12])
    x3 = float(x[(r + 3) % 12])
    x4 = float(x[(r + 4) % 12])
    x5b = float(x[(r + 5) % 12])
    x7m = float(x[(r + 10) % 12])
    x7M = float(x[(r + 11) % 12])
    support_ok = (xr >= cfg["root_min"]) and (x5 >= cfg["fifth_min"])
    if q == "maj":
        third = x4
        ref = max(xr, x5, third, 1e-6)
        if support_ok and third < cfg["third_max"]:
            cands = []
            if x2 > max(cfg["rep_min"], cfg["rep_ratio"] * third) and x2 > cfg["dom_ratio"] * x5b:
                cands.append(("sus2", x2))
            if x5b > max(cfg["rep_min"], cfg["rep_ratio"] * third) and x5b > cfg["dom_ratio"] * x2:
                cands.append(("sus4", x5b))
            if cands:
                qn = max(cands, key=lambda t: t[1])[0]
                return make_name(root, qn), f"三音缺席、{('二音' if qn == 'sus2' else '四音')}在场 → {qn}"
        if support_ok and max(x7m, x7M) >= cfg["prom"] * ref:
            if x7m >= cfg["prom_margin"] * x7M:
                return make_name(root, "7"), "七音在场 → 属七"
            if x7M >= cfg["prom_margin"] * x7m:
                return make_name(root, "maj7"), "大七音在场 → 大七"
    elif q == "min":
        third = x3
        ref = max(xr, x5, third, 1e-6)
        if support_ok and x7m >= cfg["prom"] * ref:
            return make_name(root, "min7"), "小七音在场 → 小七"
    elif q in ("7", "min7", "maj7"):
        x7 = x7M if q == "maj7" else x7m
        third = x3 if q == "min7" else x4
        base_ref = max(xr, x5, third, 1e-6)
        if x7 < cfg["sev_max"] * base_ref:
            bq = "min" if q == "min7" else "maj"
            return make_name(root, bq), f"七音很弱 → 退回{'小三' if bq == 'min' else '大三'}"
    return state_name, ""


def _norm_rows(x):
    return x.astype(np.float64) / (x.max(axis=-1, keepdims=True) + 1e-9)


def _crema_seventh_promote(ext_bar, cfg=DEFAULT_CFG):
    """CREMA 自己给同根七和弦的概率不低时，先按七和弦提出来（之后再由音级核验决定去留）。"""
    j1 = int(np.argmax(ext_bar))
    name = NAMES[j1]
    root, q = quality_of(name)
    if q not in ("maj", "min"):
        return None
    if float(ext_bar[j1]) >= cfg["crema_base_max"]:
        return None
    r = NOTE.index(root)
    if q == "maj":
        cands = [("7", r * len(QUAL) + QUAL.index("7")), ("maj7", r * len(QUAL) + QUAL.index("maj7"))]
    else:
        cands = [("min7", r * len(QUAL) + QUAL.index("min7"))]
    best = max(cands, key=lambda t: float(ext_bar[t[1]]))
    if float(ext_bar[best[1]]) >= cfg["crema_sev"]:
        return NAMES[best[1]]
    return None


def predict_bar_chords(ext_bar_probs, fft_gp, fft_mix, cfg=DEFAULT_CFG):
    """逐小节预测扩展和弦。

    参数：
      ext_bar_probs: (T,133) 每小节平均后的 CREMA 扩展概率
      fft_gp, fft_mix: (T,12) 两种音源的逐小节音级能量
    返回：每小节一个字典：
      chord        最终和弦（如 Csus2 / Dsus4 / Em / Cmaj7）
      crema_chord  CREMA 扩展词表直接 argmax 的结果（折叠前）
      prob         给前端显示的置信度（改动过的和弦用「原模型置信度 × 0.85」兜底，避免被误标成低置信）
      top3         前三名（含最终和弦）[名字, 概率]
      reason       核验改动说明（空字符串表示没改）
    """
    T = ext_bar_probs.shape[0]
    Xgp = _norm_rows(fft_gp)
    Xmx = _norm_rows(fft_mix)
    raw_idx = ext_bar_probs.argmax(axis=1)
    raw_names = [NAMES[j] for j in raw_idx]
    names = list(raw_names)
    reasons = [""] * T

    # 1) 邻接破平局
    for i in range(1, T):
        order = np.argsort(-ext_bar_probs[i])
        j1, j2 = order[0], order[1]
        if ext_bar_probs[i][j1] - ext_bar_probs[i][j2] < cfg["tie_margin"] and NAMES[j2] == names[i - 1]:
            names[i] = NAMES[j2]
            reasons[i] = "和上一小节一致（模型前两名很接近）"

    # 2) 关键音破平局
    for i in range(T):
        order = np.argsort(-ext_bar_probs[i])
        j1, j2 = order[0], order[1]
        n1, n2 = NAMES[j1], NAMES[j2]
        margin = float(ext_bar_probs[i][j1] - ext_bar_probs[i][j2])
        if n1 == "N" or n2 == "N" or margin > cfg["swap_max_margin"]:
            continue
        for X in (Xgp, Xmx):
            s1, s2 = _state_support(X[i], n1), _state_support(X[i], n2)
            if s1 < cfg["swap_weak"] and s2 >= cfg["swap_strong"] and s2 >= cfg["swap_ratio"] * max(s1, 1e-6):
                names[i] = n2
                reasons[i] = f"关键音核验：{n1} 缺音，{n2} 的音更齐"
                break

    # 3) CREMA 七音概率下限（先预升，后面再核验去留）
    pre_note = [""] * T
    for i in range(T):
        pr = _crema_seventh_promote(ext_bar_probs[i], cfg)
        if pr and pr != names[i]:
            r0, _ = quality_of(names[i])
            r1, _ = quality_of(pr)
            if r0 == r1:
                names[i] = pr
                pre_note[i] = "CREMA 给出不低的七和弦概率"

    # 4) 逐小节音级能量核验（两个音源任一通过即可）
    out = []
    for i in range(T):
        base = names[i]
        final, why = base, ""
        for X in (Xgp, Xmx):
            nm2, w2 = verify_bar(X[i], base, cfg)
            if nm2 != base:
                final, why = nm2, w2
                break
        p_raw = float(ext_bar_probs[i][int(np.argmax(ext_bar_probs[i]))])
        p_final = float(ext_bar_probs[i][INDEX[final]]) if final in INDEX else 0.0
        if final != raw_names[i]:
            prob = max(p_final, 0.85 * p_raw)
        else:
            prob = p_final
        prob = float(np.clip(prob, 0.0, 1.0))
        # top3：把最终和弦的显示置信度算进去
        scores = {NAMES[j]: float(ext_bar_probs[i][j]) for j in np.argsort(-ext_bar_probs[i])[:5]}
        scores[final] = max(scores.get(final, 0.0), prob)
        top3 = sorted(scores.items(), key=lambda kv: -kv[1])[:3]
        reason = "" if final == raw_names[i] else (reasons[i] or why or pre_note[i])
        out.append({
            "chord": final,
            "crema_chord": raw_names[i],
            "prob": round(prob, 3),
            "top3": [[n, round(float(p), 3)] for n, p in top3],
            "reason": reason,
        })
    return out


# ---------------- Phase 2：一小节内换和弦（半小节两和弦） ----------------
SPLIT_CFG = dict(
    # 前后两段各自的置信度都不低于这个值，且领先「另一边的第一候选」至少 split_margin
    split_conf=0.42, split_margin=0.18,
    # 切分点扫描范围：只认 25%~75% 之间的切点（更靠边的当作邻小节的拖尾，不单独成和弦）
    scan_lo=0.25, scan_hi=0.75, scan_step=0.05,
    # 平滑惩罚：切点越偏离正中，总分略扣一点，避免切点无意义地贴到边界
    center_penalty=0.10,
    # 每段至少要有这么多帧（约 0.2 秒）才参与平均，免得切点太贴边只剩几帧
    min_frames=8,
)


def detect_midbar_split(probs_ext, frame_times, bars, cfg=None):
    """检测一小节里换和弦的情况（例如后朋克常见的一小节 F(2拍)+G(2拍)，或流行歌 70/30 的不均分换和弦）。

    做法：在 25%~75% 之间扫一圈切分点，每个候选切点把该小节切成前/后两段，
    各自平均 CREMA 扩展概率，用「两段各自第一名的置信度之和（减去偏离正中的小惩罚）」打分，
    取分数最高的切点；再拿这个最优切点检查：两段第一名不同、都不是 N、各自置信度 ≥ split_conf、
    且领先对方的第一名 ≥ split_margin 才认。
    不改动原有 chord 判断，只作为附加信息（chord2 / split），前端和导出可按需展示。
    返回与 bars 等长的列表：None 或 dict(chord1, chord2, split, p1, p2)。
    """
    c = dict(SPLIT_CFG)
    if cfg:
        c.update(cfg)
    out = []
    for (s, e, no) in bars:
        dur = e - s
        margin = 0.12 * dur
        m_all = (frame_times >= s + margin) & (frame_times < e - margin)
        if int(m_all.sum()) < 2 * c["min_frames"]:
            out.append(None)
            continue
        best = None
        frac = c["scan_lo"]
        while frac <= c["scan_hi"] + 1e-9:
            mid = s + dur * frac
            m1 = m_all & (frame_times < mid)
            m2 = m_all & (frame_times >= mid)
            if int(m1.sum()) >= c["min_frames"] and int(m2.sum()) >= c["min_frames"]:
                a = probs_ext[m1].mean(axis=0)
                b = probs_ext[m2].mean(axis=0)
                a = a / (a.sum() + 1e-9)
                b = b / (b.sum() + 1e-9)
                j1, j2 = int(a.argmax()), int(b.argmax())
                score = float(a[j1]) + float(b[j2]) - c["center_penalty"] * abs(frac - 0.5)
                if best is None or score > best[0]:
                    best = (score, frac, a, b, j1, j2)
            frac += c["scan_step"]
        if best is None:
            out.append(None)
            continue
        _, frac, a, b, j1, j2 = best
        n1, n2 = NAMES[j1], NAMES[j2]
        p1, p2 = float(a[j1]), float(b[j2])
        if n1 == n2 or n1 == "N" or n2 == "N":
            out.append(None)
            continue
        if p1 < c["split_conf"] or p2 < c["split_conf"]:
            out.append(None)
            continue
        if p1 - float(a[j2]) < c["split_margin"] or p2 - float(b[j1]) < c["split_margin"]:
            out.append(None)
            continue
        out.append({"chord1": n1, "chord2": n2, "split": round(float(frac), 2),
                    "p1": round(p1, 3), "p2": round(p2, 3)})
    return out
