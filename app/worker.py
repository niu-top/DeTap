# -*- coding: utf-8 -*-
r"""单首歌的后台分析流水线（由 server.py 用子进程启动，一次只跑一首）。

流程：
  上传的原文件 --ffmpeg--> original.wav（44.1kHz 双声道）
            --Demucs htdemucs_6s--> stems/ 6 条音轨（人声/鼓/贝斯/吉他/钢琴/其他）
            --CREMA 和弦模型--> 逐帧和弦概率（170 类折成 24 个大小三和弦 + N）
            --beat_this final0--> 节拍点、重拍点
            --> 整理小节网格 + 每小节和弦 + 调性候选，写 analysis.json

每一步都把进度写进 songs/<id>/progress.json（先写临时文件再改名，避免前端读到半截）。
复用验证版 poc/analyze.py 里已经调好的函数，避免两套代码算出不同结果。
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path

import numpy as np

APP_DIR = Path(__file__).resolve().parent
ROOT = APP_DIR.parent
POC_DIR = ROOT / "poc"
STEMS = ["vocals", "drums", "bass", "guitar", "piano", "other"]

T_START = time.time()


def write_json_atomic(path: Path, obj):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    # Windows 上服务端/前端刚读完文件时 os.replace 偶尔会报“拒绝访问”，重试几次
    for attempt in range(12):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.05 * (attempt + 1))
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    try:
        tmp.unlink()
    except OSError:
        pass


def progress(song_dir: Path, stage: str, percent: float, message: str, **extra):
    obj = {
        "stage": stage,
        "percent": round(float(percent), 1),
        "message": message,
        "elapsed": round(time.time() - T_START, 1),
        "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    obj.update(extra)
    write_json_atomic(song_dir / "progress.json", obj)


def run_cmd(cmd, env, logf, on_percent=None):
    """跑外部命令，把输出边写日志边解析百分比（Demucs 的进度条是 \r 刷新的 tqdm）。"""
    cmd = [str(c) for c in cmd]
    logf.write("\n$ " + " ".join(cmd) + "\n")
    logf.flush()
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env)
    tail = ""
    last = -1
    while True:
        chunk = proc.stdout.read(2048)
        if not chunk:
            break
        text = chunk.decode("utf-8", "replace")
        logf.write(text)
        logf.flush()
        if on_percent is not None:
            tail = (tail + text)[-4000:]
            hits = re.findall(r"(\d+)%\|", tail)
            if hits:
                p = int(hits[-1])
                if p != last:
                    last = p
                    on_percent(p)
    proc.wait()
    return proc.returncode


def load_chord_audio(stems_dir: Path):
    """一次读取伴奏分轨，返回和弦核验用的两种混音。"""
    import soundfile as sf

    ys = None
    guitar_mix = None
    for name in ("guitar", "piano", "other", "bass"):
        p = stems_dir / f"{name}.wav"
        if name == "bass" and ys is not None:
            guitar_mix = ys.copy()
        if not p.exists():
            continue
        d, sr = sf.read(str(p), dtype="float32", always_2d=True)
        y = d.mean(axis=1) if d.shape[1] > 1 else d[:, 0]
        if sr != 44100:
            # 正常不会走到这里（分轨统一是 44.1kHz）；真遇到就退回 librosa 重采样
            import librosa
            y = librosa.resample(y, orig_sr=sr, target_sr=44100)
        if ys is None:
            ys = np.zeros(len(y), dtype=np.float32)
        if len(y) > len(ys):
            ys = np.concatenate([ys, np.zeros(len(y) - len(ys), dtype=np.float32)])
        ys[: len(y)] += y
    return guitar_mix, ys


def separate(song_dir: Path, wav: Path, logf):
    """Demucs 六轨分离；已有 6 条分轨就跳过（重复分析或预热曲库时省时间）。"""
    stems_dir = song_dir / "stems"
    if all((stems_dir / f"{n}.wav").exists() for n in STEMS):
        progress(song_dir, "separate", 60, "已有 6 条分轨，直接复用")
        return
    stems_dir.mkdir(parents=True, exist_ok=True)
    demucs_out = song_dir / "demucs_tmp"
    if demucs_out.exists():
        shutil.rmtree(demucs_out, ignore_errors=True)
    env = os.environ.copy()
    env["HF_HUB_OFFLINE"] = "1"  # 模型已在本机缓存，别去连 HuggingFace

    last_pct = {"v": 4.0}

    def on_pct(p):
        val = 6 + p * 0.54  # 0~100% 映射到总进度的 6~60%
        if val - last_pct["v"] >= 1.0 or p >= 100:
            last_pct["v"] = val
            progress(song_dir, "separate", val, f"正在把歌拆成 6 条音轨（Demucs）… {p}%")

    progress(song_dir, "separate", 5, "正在把歌拆成 6 条音轨（人声/鼓/贝斯/吉他/钢琴/其他）…")
    device = "cpu" if os.environ.get("DETAP_DESKTOP") else "cuda"
    cmd = [sys.executable, "-m", "demucs.separate", "-n", "htdemucs_6s", "-d", device, "-o", str(demucs_out), str(wav)]
    if os.environ.get("DETAP_DESKTOP"):
        cmd.extend(["--repo", str(Path(os.environ["TORCH_HOME"]) / "hub" / "checkpoints")])
    rc = run_cmd(cmd, env, logf, on_pct)
    if rc != 0 and device == "cuda":
        cmd[cmd.index("cuda")] = "cpu"
        progress(song_dir, "separate", 6, "显卡分轨没成功，改用 CPU 再试一次（会慢一些）…")
        rc = run_cmd(cmd, env, logf, on_pct)
    if rc != 0:
        raise RuntimeError("分轨失败（详细日志见歌曲目录 worker.log）")
    src = demucs_out / "htdemucs_6s" / wav.stem
    for n in STEMS:
        f = src / f"{n}.wav"
        if not f.exists():
            raise RuntimeError(f"分轨结果缺少 {n}.wav")
        dst = stems_dir / f"{n}.wav"
        if dst.exists():
            dst.unlink()
        shutil.move(str(f), str(dst))
    shutil.rmtree(demucs_out, ignore_errors=True)


def run(song_dir: Path, song_id: str, logf):
    import soundfile as sf

    meta = json.loads((song_dir / "meta.json").read_text(encoding="utf-8"))
    wav = song_dir / "original.wav"

    # ---------- 0. 转码 ----------
    progress(song_dir, "prepare", 1, "正在准备音频（统一转成 44.1kHz 双声道 wav）…")
    if not wav.exists():
        src = song_dir / meta.get("source_file", "")
        if not meta.get("source_file") or not src.exists():
            raise RuntimeError("找不到上传的原始音频文件")
        env = os.environ.copy()
        rc = run_cmd(["ffmpeg", "-y", "-v", "error", "-i", src, "-vn", "-ac", "2", "-ar", "44100", "-c:a", "pcm_s16le", wav], env, logf)
        if rc != 0 or not wav.exists():
            raise RuntimeError("ffmpeg 转码失败（文件可能不是有效音频，或格式不支持）")
    info = sf.info(str(wav))
    duration = float(info.frames) / float(info.samplerate)
    if duration < 3.0:
        raise RuntimeError("音频太短（不足 3 秒），没法分析")
    meta["duration"] = round(duration, 2)
    write_json_atomic(song_dir / "meta.json", meta)

    # ---------- 1. 分轨 ----------
    separate(song_dir, wav, logf)

    # ---------- 2. 和弦逐帧概率 ----------
    progress(song_dir, "chords", 62, "正在识别和弦（CREMA 神经模型逐帧听）…")
    sys.path.insert(0, str(POC_DIR))
    import analyze  # 复用验证版的成熟实现
    import chord_ext  # 扩展和弦性质（sus2/sus4/7/maj7/m7）+ 音级能量核验

    stems_dir = song_dir / "stems"
    t_step = time.time()
    y_guitar, y_chord = load_chord_audio(stems_dir)
    if y_chord is None or len(y_chord) == 0:
        raise RuntimeError("分轨文件读取失败")
    logf.write(f"[time] 读取分轨（吉他+钢琴+其他+贝斯）{time.time() - t_step:.1f}s\n")
    progress(song_dir, "chords", 66, "正在识别和弦（CREMA 神经模型逐帧听）…")
    t_step = time.time()
    hop_s, probs170 = analyze.crema_probs(y_chord)
    probs25 = analyze.simplify_26(probs170)  # 折叠成 25 类，留给调性打分/兼容
    probs_ext = chord_ext.crema170_to_ext(probs170)  # 保留 11 种性质
    n_frames = probs25.shape[0]
    if n_frames == 0:
        raise RuntimeError("和弦模型没有输出（音频可能太短）")
    logf.write(f"[time] CREMA 和弦推理 {time.time() - t_step:.1f}s（{n_frames} 帧，170 类→{chord_ext.N_STATE} 个扩展状态）\n")

    # ---------- 3. 节拍 / 重拍 ----------
    progress(song_dir, "beats", 78, "正在找节拍和重拍（beat_this final0）…")
    t_step = time.time()
    device = "cpu" if os.environ.get("DETAP_DESKTOP") else "cuda"
    checkpoint = "final0"
    if os.environ.get("DETAP_DESKTOP"):
        checkpoint = str(Path(os.environ["TORCH_HOME"]) / "hub" / "checkpoints" / "beat_this-final0.ckpt")
    try:
        beats, downbeats = analyze.track_beats(str(wav), device, checkpoint)
    except Exception as e:
        if device == "cpu":
            raise
        logf.write(f"\n[beats] cuda 失败（{e}），改用 cpu\n")
        beats, downbeats = analyze.track_beats(str(wav), "cpu", checkpoint)
    logf.write(f"[time] beat_this 节拍/重拍 {time.time() - t_step:.1f}s（{len(beats)} 拍 / {len(downbeats)} 重拍）\n")

    # ---------- 4. 小节 / 调性 ----------
    progress(song_dir, "aggregate", 90, "正在整理小节、给每小节定和弦、算调性…")
    t_step = time.time()
    bpm, meter, beats_per_bar = analyze.tempo_meter(beats, downbeats, duration)
    lead_resolution_bpm = bpm
    bars = analyze.make_bars(downbeats, duration, beats_per_bar)
    if not bars:
        raise RuntimeError("没识别到小节（重拍点太少），没法切小节")
    # 只纠正明显的倍速冲突。异常拍号下，若多数完整小节都能和半速四拍对上，
    # 用小节边界重新建立四拍网格，正常拍号和快速曲目仍保留模型结果。
    bar_lengths = np.asarray([end-start for start, end, _ in bars[:-1]])
    if bpm > 200 and beats_per_bar not in (2, 3, 4, 5, 6, 7) and len(bar_lengths)>=3:
        expected = 480/bpm
        aligned = abs(bar_lengths-expected)<expected*.15
        if np.count_nonzero(aligned)>len(bar_lengths)/2:
            quarter = 120/bpm
            bpm, meter, beats_per_bar = round(60/quarter,1), '4/4', 4
            beats = np.asarray([start+i*quarter for start,end,_ in bars
                                for i in range(4) if start+i*quarter < end-.02])
            downbeats = np.asarray([start for start,_,_ in bars])
            logf.write(f"[beats] 四拍小节与半速节拍一致，修正为 {bpm} BPM\n")

    frame_times = (np.arange(n_frames) + 0.5) * hop_s
    bar_probs = []      # 25 维（折叠成大小三和弦），调性打分沿用这个口径
    bar_probs_ext = []  # 133 维（扩展性质），和弦定性用这个
    for (s, e, no) in bars:
        # 用每小节中间 70% 的帧，避开换和弦瞬间的过渡（与验证版口径一致）
        margin = 0.15 * (e - s)
        mask = (frame_times >= s + margin) & (frame_times < e - margin)
        if not mask.any():
            mask = (frame_times >= s) & (frame_times < e)
        if not mask.any():
            j = int(np.clip(np.searchsorted(frame_times, 0.5 * (s + e)), 0, n_frames - 1))
            p = probs25[j]
            pe = probs_ext[j]
        else:
            p = probs25[mask].mean(axis=0)
            pe = probs_ext[mask].mean(axis=0)
        p = p / (p.sum() + 1e-9)
        pe = pe / (pe.sum() + 1e-9)
        bar_probs.append(p)
        bar_probs_ext.append(pe)
    bar_probs = np.asarray(bar_probs, dtype=np.float32)
    bar_probs_ext = np.asarray(bar_probs_ext, dtype=np.float32)

    key_name, key_top3, key_scores = analyze.estimate_key(bar_probs, bars)
    key_conf = float(key_top3[0][1] - key_top3[1][1])

    # ---------- 4.5 扩展和弦性质 + 音级能量核验 ----------
    t_ext = time.time()
    progress(song_dir, "aggregate", 93, "正在核验和弦色彩（sus2/sus4/七和弦，用实际音高核对三音/二音/四音/七音）…")
    if y_guitar is None:
        fft_gp = fft_mix = np.zeros((len(bars),12),dtype=np.float32)
    else:
        fft_gp = chord_ext.fft_pc_bars(y_guitar,44100,bars)
        fft_mix = chord_ext.fft_pc_bars(y_chord,44100,bars)
    ext_rows = chord_ext.predict_bar_chords(bar_probs_ext, fft_gp, fft_mix)
    n_changed = sum(1 for r in ext_rows if r["reason"])
    logf.write(f"[time] 扩展和弦核验 {time.time() - t_ext:.1f}s（{n_changed} 个小节做了修正；"
               f"音源=吉他+钢琴+其他 / 四轨混音）\n")
    # Phase 2：小节内换和弦检测（一半一半各是什么和弦），只附加信息、不改原判断
    split_rows = chord_ext.detect_midbar_split(probs_ext, frame_times, bars)
    n_split = sum(1 for r in split_rows if r)
    logf.write(f"[time] 小节内换和弦检测 {time.time() - t_ext:.1f}s（{n_split} 个小节前半/后半和弦不同）\n")

    bar_rows = []
    for i, (s, e, no) in enumerate(bars):
        r = ext_rows[i]
        row = {
            "bar": no,
            "start": round(float(s), 3),
            "end": round(float(e), 3),
            "chord": r["chord"],
            "prob": r["prob"],
            "top3": r["top3"],
            "crema_chord": r["crema_chord"],
            "reason": r["reason"],
            "triad": chord_ext.fold_to_triad(r["chord"]),
        }
        sr = split_rows[i]
        if sr:
            # 检测到小节内换和弦：把前半和弦作为主和弦、后半作为 chord2，前端按 split 拆开显示
            row["chord"] = sr["chord1"]
            row["triad"] = chord_ext.fold_to_triad(sr["chord1"])
            row["chord2"] = sr["chord2"]
            row["split"] = sr["split"]
        bar_rows.append(row)

    # 折叠成连续和弦段（相邻小节同和弦合并），导出和显示用
    segs = []
    for r in bar_rows:
        if segs and segs[-1]["chord"] == r["chord"]:
            segs[-1]["end"] = r["end"]
            segs[-1]["bars"].append(r["bar"])
            segs[-1]["mean_prob"] = round(float(np.mean([b["prob"] for b in bar_rows if b["bar"] in segs[-1]["bars"]])), 3)
        else:
            segs.append({"start": r["start"], "end": r["end"], "chord": r["chord"], "bars": [r["bar"]], "mean_prob": r["prob"]})

    result = {
        "id": song_id,
        "title": meta.get("title", song_id),
        "duration": round(duration, 2),
        "analyze_seconds": round(time.time() - T_START, 1),
        "analyzed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "bpm": bpm,
        "lead_resolution_bpm": lead_resolution_bpm,
        "meter": meter,
        "key": key_name,
        "key_top3": [[k, round(float(v), 3)] for k, v in key_top3],
        "key_conf": round(key_conf, 3),
        "chord_model": "CREMA 170 类扩展词表（sus2/sus4/7/maj7/m7…）+ 逐小节音级能量核验",
        "beat_model": "beat_this final0",
        "chord_source": "吉他+钢琴+其他+贝斯 混合（去掉人声和鼓）",
        "n_bars": len(bars),
        "n_beats": int(len(beats)),
        "beats": [round(float(x), 3) for x in beats],
        "downbeats": [round(float(x), 3) for x in downbeats],
        "bars": bar_rows,
        "chord_segments": segs,
        # 每小节的 25 维概率向量：改和弦后重算调性候选要用
        "bar_probs": [[round(float(x), 4) for x in row] for row in bar_probs],
    }
    logf.write(f"[time] 小节/调性整理 {time.time() - t_step:.1f}s\n")
    logf.write(f"[time] 整首合计 {time.time() - T_START:.1f}s\n")
    write_json_atomic(song_dir / "analysis.json", result)

    # 主音吉他识别失败时仍保留和弦谱。
    try:
        sys.path.insert(0, str(APP_DIR))
        import melody as melody_mod
        logf.write("[stage] 主音吉他（Basic Pitch + FretFlow）...\n")
        t_m = time.time()
        mel = melody_mod.extract_song(song_dir, result, title=meta.get("title") or song_id)
        logf.write(f"[time] 主音识别 {time.time() - t_m:.1f}s（来源 {mel.get('source')}，{mel.get('n_notes', 0)} 个音符）\n")
    except Exception as e:
        logf.write(f"[warn] 主旋律提取失败（不影响和弦谱）：{e}\n")

    # 给曲库列表用的摘要，省得每次列表都读整个 analysis.json
    meta["summary"] = {"bpm": bpm, "meter": meter, "key": key_name, "n_bars": len(bars), "n_beats": int(len(beats))}
    write_json_atomic(song_dir / "meta.json", meta)
    progress(song_dir, "done", 100, "分析完成")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--song", required=True)
    ap.add_argument("--folder", type=Path)
    args = ap.parse_args()
    song_dir = args.folder or APP_DIR / "songs" / args.song
    logf = open(song_dir / "worker.log", "w", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = logf
    try:
        run(song_dir, args.song, logf)
    except SystemExit:
        raise
    except Exception as e:
        tb = traceback.format_exc()
        logf.write("\n" + tb)
        progress(song_dir, "error", 0, f"分析失败：{e}", detail=tb[-1500:])
        raise SystemExit(1)


if __name__ == "__main__":
    main()
