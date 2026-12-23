# -*- coding: utf-8 -*-
r"""本地 Web MVP 服务（只用 Python 标准库 + 验证环境里已有的 numpy/soundfile）。

启动（必须用带依赖的那个 Python）：
    poc\.venv\Scripts\python.exe app\server.py
然后浏览器打开：http://127.0.0.1:8770

它干的事：
  - 托管前端静态页面（app/static/）
  - 上传接口：把歌存进 app/songs/<id>/，排进后台队列，由 worker.py 子进程去分析
  - 曲库接口：列表、单曲详情（含进度）、改和弦保存 + 重算调性候选、导出 JSON
  - 音频接口：原曲 / 6 条分轨的 wav（支持 Range，供浏览器拖动）
  - 模型占用：模型文件多大、曲库占了多少磁盘
"""
import argparse
import json
import os
import queue
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
ROOT = APP_DIR.parent
POC_DIR = ROOT / "poc"
SONGS_DIR = Path(os.environ.get("DETAP_SONGS_DIR", APP_DIR / "songs")).resolve()
PROJECT_LOCATIONS = SONGS_DIR / ".locations"
STATIC_DIR = APP_DIR / "static"

try:
    import numpy as np
except Exception:  # 用错 Python 时给一句人话提示
    sys.stderr.write("缺少 numpy：请用验证环境的 Python 启动，例如  poc\\.venv\\Scripts\\python.exe app\\server.py\n")
    raise

sys.path.insert(0, str(POC_DIR))
sys.path.insert(0, str(APP_DIR))
import analyze  # noqa: E402  复用验证版里的调性/和弦标签定义
import chord_ext  # noqa: E402  扩展和弦词表（sus2/sus4/7/maj7/m7…）
import melody as melody_mod  # noqa: E402  主旋律提取（人声轨 f0 → 简谱音符）

NOTE = analyze.NOTE
STATE_NAMES = analyze.STATE_NAMES
STATE_INDEX = {n: i for i, n in enumerate(STATE_NAMES)}
VALID_KEYS = [f"{n} major" for n in NOTE] + [f"{n} minor" for n in NOTE]
STEMS = ["vocals", "drums", "bass", "guitar", "piano", "other"]
STEM_CN = {"vocals": "人声", "drums": "鼓", "bass": "贝斯", "guitar": "吉他", "piano": "钢琴", "other": "其他"}
ALLOWED_EXT = {".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wma", ".aiff", ".aif", ".mp4", ".webm", ".mkv"}
MAX_UPLOAD = 300 * 1024 * 1024

MIME = {
    ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8", ".json": "application/json; charset=utf-8", ".svg": "image/svg+xml",
    ".png": "image/png", ".webp": "image/webp", ".mp4": "video/mp4", ".ttf": "font/ttf",
    ".ico": "image/x-icon", ".wasm": "application/wasm", ".txt": "text/plain; charset=utf-8",
}

DEG_CHROM = ["I", "♭II", "II", "♭III", "III", "IV", "♯IV", "V", "♭VI", "VI", "♭VII", "VII"]
DEG_MAJOR = {0: "I", 2: "II", 4: "III", 5: "IV", 7: "V", 9: "VI", 11: "VII"}
DEG_MINOR = {0: "I", 2: "II", 3: "III", 5: "IV", 7: "V", 8: "VI", 10: "VII"}
# 和弦名 = 根音 + 性质后缀；后缀里最长最具体的放前面，避免 m7b5 被当成 m
CHORD_RE = re.compile(r"^([A-G]#?)(maj7|m7b5|sus2|sus4|dim7|m7|dim|aug|m|7)?$")
MINOR_ISH = {"m", "m7", "dim", "dim7", "m7b5"}
DEG_SUFFIX = {"": "", "m": "", "m7": "7", "sus2": "sus2", "sus4": "sus4", "7": "7",
              "maj7": "maj7", "dim": "dim", "aug": "aug", "dim7": "dim7", "m7b5": "m7b5"}
ALLOWED_CHORDS = chord_ext.ALL_CHORD_NAMES


def now_str():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json_atomic(path: Path, obj):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    # Windows 上别的线程刚读完这个文件时 os.replace 偶尔会报“拒绝访问”，重试几次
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


def link_or_copy(src: Path, dst: Path):
    """优先硬链接（同一个盘上不占额外空间），不行再复制。"""
    if dst.exists():
        return
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def song_dir(sid: str) -> Path:
    if not re.match(r"^[A-Za-z0-9_-]+$", sid or ""):
        raise APIError(400, "歌曲编号不合法")
    entry = read_json(PROJECT_LOCATIONS / (sid + ".json")) or {}
    if entry.get("folder"):
        folder = Path(entry["folder"])
        if folder.is_absolute() and folder.name==sid:
            return folder
    return SONGS_DIR / sid


def project_dirs():
    ids = {p.name for p in SONGS_DIR.iterdir() if p.is_dir() and re.fullmatch(r"[A-Za-z0-9_-]+",p.name)}
    if PROJECT_LOCATIONS.exists():
        ids.update(p.stem for p in PROJECT_LOCATIONS.glob("*.json"))
    return [song_dir(sid) for sid in ids]


def dir_size_bytes(p: Path) -> int:
    if not p.exists():
        return 0
    if p.is_file():
        return p.stat().st_size
    total = 0
    for f in p.rglob("*"):
        try:
            if f.is_file():
                total += f.stat().st_size
        except OSError:
            pass
    return total


class APIError(Exception):
    def __init__(self, status, msg):
        super().__init__(msg)
        self.status = status
        self.msg = msg


# ============================ 和弦 / 调性相关计算 ============================

def parse_chord(ch):
    """'Csus2' → (根音下标 0..11, 性质后缀 'sus2')；'N' 或非法名 → None。"""
    if not ch or ch == "N":
        return None
    m = CHORD_RE.match(ch)
    if not m:
        return None
    return NOTE.index(m.group(1)), (m.group(2) or "")


def fmt_chord(root, suffix=""):
    return NOTE[root % 12] + (suffix or "")


def degree_of(chord, key_name):
    """和弦在当前调性里算几级（罗马数字；大三和弦大写、小三和弦小写，后面带上性质后缀如 sus2 / 7 / m7）。"""
    pc = parse_chord(chord)
    if not pc:
        return "—"
    root, suffix = pc
    kroot, kmode = key_name.split()
    off = (root - NOTE.index(kroot)) % 12
    table = DEG_MAJOR if kmode == "major" else DEG_MINOR
    d = table.get(off) or DEG_CHROM[off]
    roman = d.lower() if suffix in MINOR_ISH else d
    return roman + DEG_SUFFIX.get(suffix, suffix)


def transpose_key(key_name, semis):
    root, mode = key_name.split()
    return f"{NOTE[(NOTE.index(root) + semis) % 12]} {mode}"


def sanitize_overrides(raw, analysis):
    allowed = ALLOWED_CHORDS
    n_bars = int(analysis.get("n_bars") or 0)
    bars_in = raw.get("bars") if isinstance(raw, dict) else None
    bars = {}
    if isinstance(bars_in, dict):
        for k, v in bars_in.items():
            try:
                bn = int(k)
            except Exception:
                continue
            if 1 <= bn <= n_bars and isinstance(v, str) and v in allowed:
                bars[str(bn)] = v
    # 小节内换和弦：bars2 存「后半小节」的和弦；空串 "" 表示明确取消该小节的后半和弦
    bars2 = {}
    bars2_in = raw.get("bars2") if isinstance(raw, dict) else None
    if isinstance(bars2_in, dict):
        for k, v in bars2_in.items():
            try:
                bn = int(k)
            except Exception:
                continue
            if 1 <= bn <= n_bars and isinstance(v, str) and (v in allowed or v == ""):
                bars2[str(bn)] = v
    key_locked = raw.get("key_locked") if isinstance(raw, dict) else None
    if key_locked not in VALID_KEYS:
        key_locked = None
    try:
        capo = int(raw.get("capo", 0)) if isinstance(raw, dict) else 0
    except Exception:
        capo = 0
    capo = max(0, min(7, capo))
    return {
        "bars": bars,
        "bars2": bars2,
        "key_locked": key_locked,
        "capo": capo,
        "show_shape": bool(raw.get("show_shape", False)) if isinstance(raw, dict) else False,
        "updated_at": now_str(),
    }


def recompute_key(analysis, overrides):
    """按「当前生效的和弦」重新给 24 个调打分。
    没改过的小节用它原本的 25 维概率；改过的小节按你写死的和弦算 1 票。
    注意：调性决定和弦叫什么级数（先有调、再有级数）；这里是反过来用和弦统计去猜调。
    """
    edits = overrides.get("bars") or {}
    edits2 = overrides.get("bars2") or {}
    mass = np.zeros(24, dtype=np.float64)
    bars = analysis.get("bars") or []
    bar_probs = analysis.get("bar_probs") or []
    for i, b in enumerate(bars):
        key = str(b.get("bar"))
        ch = edits.get(key)
        if ch and ch in ALLOWED_CHORDS:
            # 扩展和弦（Csus2 / Dsus4 / Cmaj7…）先折叠成大小三和弦再投票；N 不计入
            st = chord_ext.fold_index(ch)
            if st < 24:
                mass[st] += 1.0
        elif i < len(bar_probs):
            mass += np.asarray(bar_probs[i][:24], dtype=np.float64)
        # 小节后半的和弦（改过的优先，否则用模型检测到的 chord2）按半票参与猜调
        ch2 = edits2.get(key, b.get("chord2") or "")
        if ch2 and ch2 in ALLOWED_CHORDS:
            st2 = chord_ext.fold_index(ch2)
            if st2 < 24:
                mass[st2] += 0.5
    _, _, scores = analyze.estimate_key(mass[None, :], bars)
    ranked = sorted(scores.items(), key=lambda kv: -kv[1])[:5]
    eff_key = overrides.get("key_locked") or analysis.get("key") or ranked[0][0]
    cands = [[k, round(float(v), 3)] for k, v in ranked]
    return cands, eff_key, float(scores.get(eff_key, 0.0))


def fold_segments(rows):
    """把逐小节和弦折叠成连续和弦段；小节内有 chord2 时按切分点拆成两段。"""
    segs = []
    for r in rows:
        pieces = [(r["start"], r["end"], r["chord"])]
        if r.get("chord2"):
            t = r["start"] + (r["end"] - r["start"]) * float(r.get("split") or 0.5)
            pieces = [(r["start"], t, r["chord"]), (t, r["end"], r["chord2"])]
        for (s0, e0, ch) in pieces:
            if segs and segs[-1]["chord"] == ch and abs(segs[-1]["end"] - s0) < 1e-6:
                segs[-1]["end"] = e0
                if r["bar"] not in segs[-1]["bars"]:
                    segs[-1]["bars"].append(r["bar"])
            else:
                segs.append({"start": s0, "end": e0, "chord": ch, "bars": [r["bar"]]})
    return segs


def build_export(sid):
    d = song_dir(sid)
    meta = read_json(d / "meta.json") or {}
    analysis = read_json(d / "analysis.json")
    if not analysis:
        raise APIError(404, "这首歌还没分析完，不能导出")
    ov = sanitize_overrides(read_json(d / "overrides.json") or {}, analysis)
    cands, eff_key, eff_score = recompute_key(analysis, ov)
    capo = ov["capo"]
    edits = ov["bars"]
    edits2 = ov["bars2"]
    rows = []
    for b in analysis["bars"]:
        key = str(b["bar"])
        ch = edits.get(key, b["chord"])
        pc = parse_chord(ch)
        row = {
            "bar": b["bar"],
            "start": b["start"],
            "end": b["end"],
            "chord": ch,
            "degree": degree_of(ch, eff_key),
            "fingering_chord": (fmt_chord(pc[0] - capo, pc[1]) if pc else "N"),
            "source": "user" if key in edits else "auto",
            "confidence": b["prob"],
            "model_chord": b["chord"],
        }
        # 小节内换和弦（后半小节的和弦）：改过的优先，否则用模型检测到的
        model2 = b.get("chord2") or ""
        ch2 = edits2.get(key, model2)
        if ch2:
            pc2 = parse_chord(ch2)
            row["chord2"] = ch2
            row["split"] = round(float(b.get("split") or 0.5), 2)
            row["degree2"] = degree_of(ch2, eff_key)
            row["fingering_chord2"] = (fmt_chord(pc2[0] - capo, pc2[1]) if pc2 else "N")
            row["chord2_source"] = "user" if key in edits2 else "auto"
            row["model_chord2"] = model2
        rows.append(row)
    return {
        "title": meta.get("title", sid),
        "exported_at": now_str(),
        "duration": analysis["duration"],
        "bpm": analysis["bpm"],
        "meter": analysis["meter"],
        "key": eff_key,
        "key_source": "locked_by_user" if ov["key_locked"] else "auto",
        "key_candidates": cands[:3],
        "key_score": round(eff_score, 3),
        "key_note": "调性是按当前生效的各小节和弦统计猜出来的；关系大小调（比如 C 大调和 A 小调）天生很难分，只作参考。",
        "capo": capo,
        "fingering_key": transpose_key(eff_key, -capo),
        "bars": rows,
        "chord_segments": fold_segments(rows),
        "analysis": {
            "chord_model": analysis.get("chord_model"),
            "beat_model": analysis.get("beat_model"),
            "analyzed_at": analysis.get("analyzed_at"),
            "auto_key": analysis.get("key"),
            "auto_key_top3": analysis.get("key_top3"),
            "edited_bars": len(edits),
        },
    }


# ============================ 文件 / 曲库 ============================

def scan_library():
    songs = []
    if not SONGS_DIR.exists():
        return songs
    for d in project_dirs():
        if not d.is_dir():
            continue
        meta = read_json(d / "meta.json")
        if not meta:
            continue
        prog = read_json(d / "progress.json") or {"stage": "pending", "percent": 0, "message": "还没开始分析"}
        stage = prog.get("stage", "pending")
        if (d / "analysis.json").exists() and stage != "error":
            stage = "done"
        songs.append({
            "id": meta.get("id", d.name),
            "title": meta.get("title", d.name),
            "filename": meta.get("filename", ""),
            "duration": meta.get("duration"),
            "created_at": meta.get("created_at"),
            "created_ts": meta.get("created_ts", 0),
            "origin": meta.get("origin", "upload"),
            "status": stage,
            "percent": prog.get("percent", 0),
            "message": prog.get("message", ""),
            "elapsed": prog.get("elapsed"),
            "summary": meta.get("summary"),
        })
    songs.sort(key=lambda s: -(s.get("created_ts") or 0))
    return songs


def get_peaks(sid, n=1600):
    d = song_dir(sid)
    cache = d / "peaks.json"
    cached = read_json(cache)
    if cached:
        return cached
    wav = d / "original.wav"
    if not wav.exists():
        raise APIError(404, "原曲还不存在")
    import soundfile as sf
    data, sr = sf.read(str(wav), dtype="float32", always_2d=True)
    mono = data.mean(axis=1) if data.shape[1] > 1 else data[:, 0]
    bucket = max(1, len(mono) // n)
    usable = (len(mono) // bucket) * bucket
    peaks = np.abs(mono[:usable]).reshape(-1, bucket).max(axis=1)
    mx = float(peaks.max()) or 1.0
    peaks = (peaks / mx) ** 0.75  # 稍微提一下安静段落，方便看结构
    obj = {"n": int(len(peaks)), "duration": round(len(mono) / sr, 3), "peaks": [round(float(x), 3) for x in peaks]}
    write_json_atomic(cache, obj)
    return obj


def api_song_detail(sid):
    d = song_dir(sid)
    meta = read_json(d / "meta.json")
    if not meta:
        raise APIError(404, "曲库里没有这首歌")
    prog = read_json(d / "progress.json") or {"stage": "pending", "percent": 0, "message": "还没开始分析"}
    analysis = read_json(d / "analysis.json")
    if analysis is None and prog.get("stage") in ("pending", "queued"):
        # 预热曲库/上传后点开：按需启动分析（排队也走这里）
        mark_queued_if_idle(d)
        enqueue(sid)
    ov_raw = read_json(d / "overrides.json") or {}
    resp = {"meta": meta, "progress": prog, "analysis": analysis, "overrides": ov_raw}
    if analysis:
        ov = sanitize_overrides(ov_raw, analysis)
        cands, eff_key, eff_score = recompute_key(analysis, ov)
        resp["key_candidates"] = cands
        resp["effective_key"] = eff_key
        resp["effective_score"] = round(eff_score, 3)
    return resp


def mark_queued_if_idle(d: Path):
    prog = read_json(d / "progress.json")
    if not prog or prog.get("stage") in ("pending", "done", "error"):
        if not (d / "analysis.json").exists():
            write_json_atomic(d / "progress.json", {"stage": "queued", "percent": 0, "message": "排队中，马上开始…", "elapsed": 0})


# ============================ 后台任务队列（一次一首，免得显卡爆） ============================

JOB_Q = queue.Queue()
JOB_LOCK = threading.Lock()
JOB_PENDING = set()
JOB_RUNNING = set()


def enqueue(sid):
    with JOB_LOCK:
        if sid in JOB_PENDING or sid in JOB_RUNNING:
            return False
        JOB_PENDING.add(sid)
    JOB_Q.put(sid)
    return True


def worker_loop():
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    while True:
        sid = JOB_Q.get()
        with JOB_LOCK:
            JOB_PENDING.discard(sid)
            JOB_RUNNING.add(sid)
        try:
            d = song_dir(sid)
            if not (d / "meta.json").exists():
                continue
            proc = subprocess.run([sys.executable, str(APP_DIR / "worker.py"), "--song", sid, "--folder", str(d)], cwd=str(APP_DIR), creationflags=flags)
            if proc.returncode != 0:
                prog = read_json(d / "progress.json") or {}
                if prog.get("stage") != "error":
                    write_json_atomic(d / "progress.json", {
                        "stage": "error", "percent": 0,
                        "message": "分析进程异常退出（详细日志见歌曲目录 worker.log）", "elapsed": 0,
                    })
        except Exception as e:
            traceback.print_exc()
            try:
                write_json_atomic(song_dir(sid) / "progress.json", {"stage": "error", "percent": 0, "message": f"启动分析失败：{e}", "elapsed": 0})
            except Exception:
                pass
        finally:
            with JOB_LOCK:
                JOB_RUNNING.discard(sid)


def seed_library():
    """把验证阶段已经采好的 6 首歌挂进曲库：原曲和分轨用硬链接（不额外占磁盘），
    第一次点开时再由 worker 补跑「和弦+节拍+调性」（分轨会直接复用）。"""
    gt = read_json(POC_DIR / "gt_v2.json") or {}
    songs = gt.get("songs") or []
    for i, s in enumerate(songs):
        sid = s.get("id")
        if not sid:
            continue
        raw = POC_DIR / "data" / "raw" / f"{sid}.wav"
        stems_src = POC_DIR / "out" / "stems" / "htdemucs_6s" / sid
        if not raw.exists() or not stems_src.exists():
            continue
        d = SONGS_DIR / sid
        if (d / "meta.json").exists():
            continue
        (d / "stems").mkdir(parents=True, exist_ok=True)
        link_or_copy(raw, d / "original.wav")
        for n in STEMS:
            f = stems_src / f"{n}.wav"
            if f.exists():
                link_or_copy(f, d / "stems" / f"{n}.wav")
        duration = None
        try:
            import soundfile as sf
            info = sf.info(str(d / "original.wav"))
            duration = round(info.frames / info.samplerate, 2)
        except Exception:
            pass
        meta = {
            "id": sid, "title": s.get("title", sid), "filename": f"{sid}.wav", "origin": "seed",
            "created_at": now_str(), "created_ts": 1700000000 + i, "duration": duration, "source_file": None,
        }
        write_json_atomic(d / "meta.json", meta)
        write_json_atomic(d / "progress.json", {"stage": "queued", "percent": 0, "message": "还没分析（点开这首歌会自动开始）", "elapsed": 0})


def recover_jobs():
    """服务重启后：上传的歌曲如果之前排队/分析到一半被打断，就重新排队；预热曲库的不自动跑（点开才跑）。"""
    if not SONGS_DIR.exists():
        return
    for d in project_dirs():
        if not d.is_dir():
            continue
        meta = read_json(d / "meta.json")
        if not meta or meta.get("origin") != "upload":
            continue
        if (d / "analysis.json").exists():
            continue
        prog = read_json(d / "progress.json") or {}
        stage = prog.get("stage")
        if stage == "error":
            continue
        if stage in ("prepare", "separate", "chords", "beats", "aggregate"):
            # 判断是不是还有孤儿 worker 在跑：进度 60 秒内更新过就再等等
            upd = prog.get("updated") or ""
            try:
                age = time.time() - time.mktime(time.strptime(upd, "%Y-%m-%d %H:%M:%S"))
            except Exception:
                age = 9999
            if age < 60:
                continue
        write_json_atomic(d / "progress.json", {"stage": "queued", "percent": 0, "message": "重新排队分析…", "elapsed": 0})
        enqueue(d.name)


# ============================ 系统占用信息 ============================

_SYSINFO_CACHE = {"ts": 0, "venv_mb": None}


def torch_ckpt_dir() -> Path:
    if os.environ.get("TORCH_HOME"):
        return Path(os.environ["TORCH_HOME"]) / "hub" / "checkpoints"
    home = os.environ.get("USERPROFILE") or str(Path.home())
    return Path(home) / ".cache" / "torch" / "hub" / "checkpoints"


def model_inventory():
    checkpoints = torch_ckpt_dir()
    files = {
        "六轨分离": checkpoints / "5c90dfd2-34c22ccb.th",
        "节拍识别": checkpoints / "beat_this-final0.ckpt",
        "和弦识别": POC_DIR / "models" / "crema_chords.onnx",
        "主音识别": APP_DIR / "nmp.onnx",
    }
    return [{"name": name, "installed": path.is_file() and path.stat().st_size > 0}
            for name, path in files.items()]


def device_assessment():
    ram = None
    if sys.platform == "win32":
        import ctypes
        class MemoryStatus(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                (name, ctypes.c_ulonglong) for name in
                ("total", "available", "page_total", "page_available", "virtual_total", "virtual_available", "extended")]
        memory = MemoryStatus()
        memory.length = ctypes.sizeof(memory)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory)):
            ram = round(memory.total / 2**30, 1)
    cores = os.cpu_count() or 1
    free = round(shutil.disk_usage(SONGS_DIR).free / 2**30, 1)
    result = {"logical_cores":cores, "ram_gib":ram, "free_gib":free}
    try:
        probe = subprocess.run([sys.executable, str(APP_DIR / "device_probe.py")],
                               capture_output=True, encoding="utf-8", errors="replace", check=True, timeout=110,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        result.update(json.loads(probe.stdout.splitlines()[-1]))
    except subprocess.TimeoutExpired:
        result.update(cpu={"status":"unavailable","detail":"实测超时。"}, gpu={"status":"unavailable","detail":"未得到推理结果。"})
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        result.update(cpu={"status":"failed","detail":"分轨测试无法启动。"}, gpu={"status":"unavailable","detail":"未得到推理结果。"})
    return result


def _measure_venv():
    venv = ROOT / "runtime" if os.environ.get("DETAP_DESKTOP") else POC_DIR / ".venv"
    if venv.exists():
        _SYSINFO_CACHE["venv_mb"] = round(dir_size_bytes(venv) / (1024 * 1024), 0)
    else:
        _SYSINFO_CACHE["venv_mb"] = 0


def _size_own_shared(p: Path):
    """统计目录大小：nlink>1 的硬链接（和验证曲库共用的文件）不算新增占用，单独记一笔。"""
    own = shared = 0
    for f in p.rglob("*"):
        try:
            if f.is_file():
                st = f.stat()
                if st.st_nlink > 1:
                    shared += st.st_size
                else:
                    own += st.st_size
        except OSError:
            pass
    return own, shared


def api_sysinfo():
    cdir = torch_ckpt_dir()
    crema = POC_DIR / "models" / "crema_chords.onnx"
    beat = cdir / "beat_this-final0.ckpt"
    th_files = sorted(cdir.glob("*.th")) if cdir.exists() else []
    demucs_bytes = sum(f.stat().st_size for f in th_files)
    mb = lambda b: round(b / (1024 * 1024), 1)
    models = [
        {"key": "chords", "name": "CREMA（和弦识别）", "file": "crema_chords.onnx",
         "size_mb": mb(crema.stat().st_size) if crema.exists() else None,
         "note": "神经网络逐帧听和弦，保留 170 类里的 sus2/sus4/7/maj7/m7 等性质；再用逐小节音级能量核对三音/二音/四音/七音（纯 numpy FFT，不额外占模型磁盘）；跑在 CPU 上"},
        {"key": "stems", "name": "Demucs htdemucs_6s（分轨）", "file": ", ".join(f.name for f in th_files) or "无",
         "size_mb": mb(demucs_bytes),
         "note": "把歌拆成 人声 / 鼓 / 贝斯 / 吉他 / 钢琴 / 其他 6 条音轨；跑在显卡上"},
        {"key": "beats", "name": "beat_this final0（节拍 / 重拍）", "file": "beat_this-final0.ckpt",
         "size_mb": mb(beat.stat().st_size) if beat.exists() else None,
         "note": "找每一拍和每小节第一拍，用来推 BPM、拍号和小节线；跑在显卡上"},
    ]
    total_model = round(sum(m["size_mb"] or 0 for m in models), 1)
    if _SYSINFO_CACHE["venv_mb"] is None:
        threading.Thread(target=_measure_venv, daemon=True).start()
    n_songs = 0
    stems_own, stems_shared = 0, 0
    if SONGS_DIR.exists():
        for d in project_dirs():
            if d.is_dir() and (d / "meta.json").exists():
                n_songs += 1
                a, b = _size_own_shared(d / "stems")
                stems_own += a
                stems_shared += b
    own, shared = _size_own_shared(SONGS_DIR)
    if SONGS_DIR.exists():
        for d in project_dirs():
            if d.parent!=SONGS_DIR:
                a,b = _size_own_shared(d)
                own += a
                shared += b
    return {
        "models": models,
        "total_model_mb": total_model,
        "runtime": [
            {"name": "Python 运行环境（含 PyTorch / CUDA，开发验证用的 .venv）",
             "size_mb": _SYSINFO_CACHE["venv_mb"],
             "note": "目前只在开发机验证时用到；以后正式打包成 exe 可以单独精简，不一定要带这么大"},
        ],
        "storage": {
            "songs": n_songs,
            "songs_mb": mb(own),
            "shared_mb": mb(shared),
            "stems_mb": mb(stems_own),
            "per_song_note": "每首歌 = 原曲 wav + 6 条分轨 wav，新上传一首大约占 70–200 MB（看歌长）；转成 mp3 能省到 1/5 左右（以后再做）",
        },
        "all_local": "所有模型都在本机跑，不上传音频、不联网也能用",
    }


# ============================ 后台任务：上传 / 改和弦 / 重分析 ============================

def new_song_id():
    return time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)


# ============================ HTTP 服务 ============================

class HandlerCompat:
    pass


def _load_melody_ops(sd: Path):
    """读主旋律的手动纠错记录：{原音符下标: {midi: 新音高} 或 {del: True}}。"""
    p = sd / "melody_overrides.json"
    if not p.exists():
        return {}
    try:
        return dict((json.loads(p.read_text(encoding="utf-8")) or {}).get("ops") or {})
    except Exception:
        return {}


def apply_melody_ops(mel: dict, ops: dict):
    """把用户手动改过的音高/删除套到主旋律结果上，并给每个音附上原下标 oi（前端编辑用稳定编号）。"""
    out = []
    n_edited = 0
    tonic = melody_mod.key_to_tonic_pc(mel.get("key"))
    for i, n in enumerate(mel.get("notes") or []):
        op = ops.get(str(i)) or {}
        if op.get("del"):
            n_edited += 1
            continue
        nn = dict(n)
        nn["oi"] = i
        new_midi = op.get("midi")
        if new_midi is not None and int(new_midi) != int(n["midi"]):
            m = max(21, min(108, int(new_midi)))     # A0–C8，别跑出 MIDI 范围
            nn["midi"] = m
            nn["name"] = melody_mod.NOTE_NAMES[m % 12] + str(m // 12 - 1)
            deg, oc = melody_mod.jianpu(m, tonic)
            nn["deg"], nn["octave"] = deg, oc
            nn["edited"] = True
            n_edited += 1
        if "tech" in op:
            nn["tech"] = op["tech"]
            nn["tech_manual"] = True
        elif nn.get("edited") or (out and (out[-1]["oi"]!=i-1 or out[-1].get("edited"))):
            nn.pop("tech",None)
        out.append(nn)
    res = dict(mel)
    res["notes"] = out
    res["n_notes"] = len(out)
    res["n_ops"] = len(ops)
    res["n_edited"] = n_edited
    return res


def api_melody(sid: str):
    """读主旋律结果（套用手动纠错）；没有就现场提取一次（会缓存成 melody.json，之后再读很快）。"""
    sd = song_dir(sid)
    mp = sd / "melody.json"
    if mp.exists():
        try:
            mel = json.loads(mp.read_text(encoding="utf-8"))
            if mel.get("technique_version")!=melody_mod.TECHNIQUE_VERSION:
                try:
                    with MELODY_UPGRADE_LOCK:
                        mel = read_json(mp) or mel
                        mel = melody_mod.upgrade_techniques(sd,mel)
                except Exception:
                    traceback.print_exc()
            return apply_melody_ops(mel, _load_melody_ops(sd))
        except Exception:
            pass
    aj = sd / "analysis.json"
    if not aj.exists():
        return {"error": "还没有分析结果", "notes": [], "n_notes": 0}
    analysis = json.loads(aj.read_text(encoding="utf-8"))
    title = sid
    mj = sd / "meta.json"
    if mj.exists():
        try:
            title = json.loads(mj.read_text(encoding="utf-8")).get("title") or title
        except Exception:
            pass
    mel = melody_mod.extract_song(sd, analysis, title=title)
    return apply_melody_ops(mel, _load_melody_ops(sd))


MELODY_UPGRADE_LOCK = threading.Lock()
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: E402


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "PuBenLocal/0.1"

    def log_message(self, fmt, *args):
        sys.stdout.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), fmt % args))
        sys.stdout.flush()

    # ---------- 响应工具 ----------
    def send_json(self, obj, status=200, filename=None, headers=None):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        if filename:
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + urllib.parse.quote(filename))
        self.end_headers()
        self.wfile.write(body)

    def send_text(self, text, status=200, ctype="text/plain; charset=utf-8"):
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_bytes(self, body: bytes, ctype: str, filename: str = None, status: int = 200):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if filename:
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + urllib.parse.quote(filename))
        self.end_headers()
        self.wfile.write(body)

    def send_file(self, path: Path, ctype: str, download: str = None):
        if not path.exists():
            return self.send_json({"error": "文件不存在"}, 404)
        size = path.stat().st_size
        start, end, status = 0, size - 1, 200
        rng = self.headers.get("Range")
        if rng and rng.startswith("bytes="):
            m = re.match(r"bytes=(\d*)-(\d*)", rng)
            if m:
                a, b = m.groups()
                if a == "" and b:
                    start, end = max(0, size - int(b)), size - 1
                else:
                    start = int(a or 0)
                    end = int(b) if b else size - 1
                if start > end or start >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                end = min(end, size - 1)
                status = 206
        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        if download:
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + urllib.parse.quote(download))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            with open(path, "rb") as f:
                f.seek(start)
                remain = length
                while remain > 0:
                    chunk = f.read(min(1 << 20, remain))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remain -= len(chunk)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    # ---------- GET ----------
    def do_GET(self):
        try:
            u = urllib.parse.urlparse(self.path)
            p = urllib.parse.unquote(u.path)
            qs = urllib.parse.parse_qs(u.query)
            if p in ("/", "/index.html"):
                return self.send_file(STATIC_DIR / "entry.html", "text/html; charset=utf-8")
            if p in ("/library", "/library/"):
                return self.send_file(STATIC_DIR / "index.html", "text/html; charset=utf-8")
            if p == "/favicon.ico":
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if p.startswith("/static/"):
                rel = p[len("/static/"):]
                fp = (STATIC_DIR / rel).resolve()
                if STATIC_DIR.resolve() not in fp.parents:
                    return self.send_json({"error": "forbidden"}, 403)
                return self.send_file(fp, MIME.get(fp.suffix.lower(), "application/octet-stream"))
            if p == "/api/desktop-ready" and os.environ.get("DETAP_NATIVE_WINDOW") == "1":
                return self.send_json({"ready": True}, headers={"X-DeTap-Desktop": "1"})
            if p == "/api/device-assessment":
                return self.send_json(device_assessment())
            if p == "/api/model-inventory":
                return self.send_json({"models": model_inventory(), "update_source": None})
            if p == "/api/sysinfo":
                return self.send_json(api_sysinfo())
            if p == "/api/songs":
                return self.send_json({"songs": scan_library()})
            if p == "/api/project-defaults":
                local = self.client_address[0] in ("127.0.0.1","::1")
                return self.send_json({"folder":str(SONGS_DIR) if local else "", "canChooseFolder":local})
            m = re.match(r"^/api/songs/([A-Za-z0-9_-]+)/melody$", p)
            if m:
                return self.send_json(api_melody(m.group(1)))
            m = re.match(r"^/api/songs/([A-Za-z0-9_-]+)/melody\.mid$", p)
            if m:
                sid = m.group(1)
                data = api_melody(sid)
                if not data.get("notes"):
                    return self.send_json({"error": "还没有主旋律可导出"}, 404)
                mid = melody_mod.melody_to_midi(data)
                fname = re.sub(r'[\\/:*?"<>|]', "_", f"{data.get('title') or sid} - 主旋律.mid")
                return self.send_bytes(mid, "audio/midi", filename=fname)
            m = re.match(r"^/api/songs/([A-Za-z0-9_-]+)$", p)
            if m:
                return self.send_json(api_song_detail(m.group(1)))
            m = re.match(r"^/api/songs/([A-Za-z0-9_-]+)/peaks$", p)
            if m:
                return self.send_json(get_peaks(m.group(1)))
            m = re.match(r"^/api/songs/([A-Za-z0-9_-]+)/export$", p)
            if m:
                sid = m.group(1)
                data = build_export(sid)
                fname = re.sub(r'[\\/:*?"<>|]', "_", f"{data['title']} - 和弦谱.json")
                return self.send_json(data, filename=fname)
            m = re.match(r"^/api/songs/([A-Za-z0-9_-]+)/log$", p)
            if m:
                logp = song_dir(m.group(1)) / "worker.log"
                if not logp.exists():
                    return self.send_text("（还没有日志）")
                text = logp.read_text(encoding="utf-8", errors="replace")
                return self.send_text(text[-6000:])
            m = re.match(r"^/api/media/([A-Za-z0-9_-]+)/(.+)$", p)
            if m:
                return self.api_media(m.group(1), m.group(2), qs)
            return self.send_json({"error": "接口不存在"}, 404)
        except APIError as e:
            return self.send_json({"error": e.msg}, e.status)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception as e:
            traceback.print_exc()
            try:
                self.send_json({"error": f"服务器内部错误：{e}"}, 500)
            except Exception:
                pass

    # ---------- POST ----------
    def do_POST(self):
        try:
            u = urllib.parse.urlparse(self.path)
            p = urllib.parse.unquote(u.path)
            qs = urllib.parse.parse_qs(u.query)
            if p == "/api/upload":
                return self.api_upload(qs)
            if p == "/api/project-folder":
                return self.choose_project_folder()
            m = re.match(r"^/api/songs/([A-Za-z0-9_-]+)/chord-review$", p)
            if m:
                return self.api_chord_review(m.group(1))
            m = re.match(r"^/api/songs/([A-Za-z0-9_-]+)/overrides$", p)
            if m:
                return self.api_save_overrides(m.group(1))
            m = re.match(r"^/api/songs/([A-Za-z0-9_-]+)/reanalyze$", p)
            if m:
                return self.api_reanalyze(m.group(1))
            m = re.match(r"^/api/songs/([A-Za-z0-9_-]+)/melody/edit$", p)
            if m:
                return self.api_edit_melody(m.group(1))
            return self.send_json({"error": "接口不存在"}, 404)
        except APIError as e:
            return self.send_json({"error": e.msg}, e.status)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception as e:
            traceback.print_exc()
            try:
                self.send_json({"error": f"服务器内部错误：{e}"}, 500)
            except Exception:
                pass

    # ---------- DELETE ----------
    def do_DELETE(self):
        try:
            u = urllib.parse.urlparse(self.path)
            p = urllib.parse.unquote(u.path)
            m = re.match(r"^/api/songs/([A-Za-z0-9_-]+)$", p)
            if not m:
                return self.send_json({"error": "接口不存在"}, 404)
            sid = m.group(1)
            d = song_dir(sid)
            if not (d / "meta.json").exists():
                raise APIError(404, "曲库里没有这首歌")
            with JOB_LOCK:
                busy = sid in JOB_RUNNING or sid in JOB_PENDING
            if busy:
                raise APIError(409, "这首歌正在分析，等它跑完再删")
            shutil.rmtree(d)
            (PROJECT_LOCATIONS / (sid + ".json")).unlink(missing_ok=True)
            return self.send_json({"ok": True})
        except APIError as e:
            return self.send_json({"error": e.msg}, e.status)
        except Exception as e:
            traceback.print_exc()
            try:
                self.send_json({"error": f"删除失败：{e}"}, 500)
            except Exception:
                pass

    # ---------- 具体接口 ----------
    def api_chord_review(self, sid):
        from chord_review import LOCK, VERSION, review_audio

        folder = song_dir(sid)
        original = folder / "original.wav"
        if not original.is_file() or not (folder/"analysis.json").is_file():
            raise APIError(404,"请先等歌曲分析完成")
        cache = folder / "chord_review.json"
        signature = [VERSION,original.stat().st_mtime_ns,original.stat().st_size]
        with LOCK:
            data = read_json(cache) or {}
            if data.get("signature")!=signature:
                data = {"signature":signature,"spans":review_audio(original)}
                write_json_atomic(cache,data)
        return self.send_json({"spans":data["spans"]})

    def require_local_folder_access(self):
        origin = self.headers.get("Origin")
        if self.client_address[0] not in ("127.0.0.1","::1") or (
                origin and urllib.parse.urlsplit(origin).netloc!=self.headers.get("Host")):
            raise APIError(403,"请在运行软件的电脑上选择保存目录")

    def choose_project_folder(self):
        self.require_local_folder_access()
        script = """
import sys, tkinter
from tkinter import filedialog
root = tkinter.Tk()
root.withdraw()
root.attributes('-topmost', True)
folder = filedialog.askdirectory(parent=root, initialdir=sys.argv[1], mustexist=True, title='选择项目保存目录')
root.destroy()
sys.stdout.buffer.write(folder.encode('utf-8'))
"""
        try:
            choice = subprocess.run([sys.executable,"-c",script,str(SONGS_DIR)],
                                    capture_output=True,check=True,timeout=180,
                                    creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        except (OSError,subprocess.SubprocessError):
            raise APIError(400,"无法打开文件夹选择器，可以直接填写完整路径")
        return self.send_json({"folder":choice.stdout.decode("utf-8")})

    def api_media(self, sid, rel, qs):
        d = song_dir(sid)
        meta = read_json(d / "meta.json") or {}
        title = meta.get("title") or sid
        if rel == "video":
            source = meta.get("source_file") or ""
            video_types = {"source.mp4":"video/mp4", "source.webm":"video/webm",
                           "source.mkv":"video/x-matroska"}
            if source not in video_types or not (d / source).is_file():
                return self.send_json({"error": "没有原视频"}, 404)
            return self.send_file(d / source, video_types[source])
        if rel == "original.wav":
            path = d / "original.wav"
            fname = f"{title} - 原曲.wav"
        else:
            m = re.match(r"^stems/(vocals|drums|bass|guitar|piano|other)\.wav$", rel)
            if not m:
                return self.send_json({"error": "找不到音频"}, 404)
            name = m.group(1)
            path = d / "stems" / f"{name}.wav"
            fname = f"{title} - {STEM_CN[name]}.wav"
        if not path.exists():
            return self.send_json({"error": "音频还不存在（可能还在分析）"}, 404)
        return self.send_file(path, "audio/wav", fname if "download" in qs else None)

    def api_upload(self, qs):
        name = (qs.get("name") or ["audio"])[0].strip() or "audio"
        title = ((qs.get("title") or [""])[0] or "").strip() or Path(name).stem
        ext = Path(name).suffix.lower()
        if ext not in ALLOWED_EXT:
            raise APIError(400, "暂时只支持常见音视频文件：mp3 / wav / flac / m4a / aac / ogg / opus / wma / mp4 等")
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except Exception:
            length = 0
        if length <= 0:
            raise APIError(400, "没收到文件内容")
        if length > MAX_UPLOAD:
            raise APIError(413, "文件太大（上限 300MB）")
        sid = new_song_id()
        folder = ((qs.get("folder") or [""])[0]).strip()
        parent = SONGS_DIR
        if folder:
            self.require_local_folder_access()
            candidate = Path(folder)
            if not candidate.is_absolute() or not candidate.is_dir():
                raise APIError(400,"保存路径必须是已有文件夹的完整路径")
            parent = candidate.resolve()
        d = parent / sid
        try:
            d.mkdir(exist_ok=False)
        except OSError:
            raise APIError(400,"无法在这个位置创建项目，请换一个可写目录")
        src_name = "source" + ext
        remain = length
        try:
            with open(d / src_name, "wb") as f:
                while remain > 0:
                    chunk = self.rfile.read(min(1 << 20, remain))
                    if not chunk:
                        break
                    f.write(chunk)
                    remain -= len(chunk)
        except Exception:
            shutil.rmtree(d, ignore_errors=True)
            raise
        if remain > 0:
            shutil.rmtree(d, ignore_errors=True)
            raise APIError(400, "上传中断，文件没收全，请重试")
        meta = {
            "id": sid, "title": title, "filename": name, "source_file": src_name, "origin": "upload",
            "created_at": now_str(), "created_ts": time.time(), "duration": None,
        }
        try:
            write_json_atomic(d / "meta.json", meta)
            write_json_atomic(d / "progress.json", {"stage": "queued", "percent": 0, "message": "已收到文件，排队中…", "elapsed": 0})
            if parent!=SONGS_DIR:
                PROJECT_LOCATIONS.mkdir(exist_ok=True)
                write_json_atomic(PROJECT_LOCATIONS / (sid + ".json"),{"folder":str(d)})
        except OSError:
            shutil.rmtree(d,ignore_errors=True)
            raise APIError(400,"无法保存项目，请检查目录权限")
        enqueue(sid)
        return self.send_json({"id": sid, "title": title, "folder":str(d) if self.client_address[0] in ("127.0.0.1","::1") else ""})

    def api_save_overrides(self, sid):
        d = song_dir(sid)
        analysis = read_json(d / "analysis.json")
        if not analysis:
            raise APIError(400, "这首歌还没分析完，暂时不能改")
        try:
            n = int(self.headers.get("Content-Length") or 0)
            raw = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
        except Exception:
            raise APIError(400, "提交的内容不是合法 JSON")
        ov = sanitize_overrides(raw, analysis)
        write_json_atomic(d / "overrides.json", ov)
        cands, eff_key, eff_score = recompute_key(analysis, ov)
        return self.send_json({
            "overrides": ov, "key_candidates": cands,
            "effective_key": eff_key, "effective_score": round(eff_score, 3),
        })

    def api_edit_melody(self, sid):
        """主旋律手动纠错：{i: 原下标, midi: 新音高} 改音高；{i, del: true} 删音；{i, clear: true} 还原单个；{reset: true} 全部还原。"""
        d = song_dir(sid)
        if not (d / "melody.json").exists():
            api_melody(sid)      # 没提取过就先提取一次
        raw = read_json(d / "melody.json")
        if not raw or not raw.get("notes"):
            raise APIError(400, "这首歌还没有主旋律可改")
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
        except Exception:
            raise APIError(400, "提交的内容不是合法 JSON")
        ops = dict(_load_melody_ops(d))
        if body.get("reset"):
            ops = {}
        else:
            try:
                i = int(body.get("i"))
            except Exception:
                raise APIError(400, "缺少音符编号 i")
            notes = raw["notes"]
            if i < 0 or i >= len(notes):
                raise APIError(400, "音符编号不存在")
            base = notes[i]
            if body.get("clear"):
                ops.pop(str(i), None)
            elif body.get("del"):
                ops[str(i)] = {"del": True}
            elif "tech" in body:
                tech = body["tech"]
                if not isinstance(tech,str) or (tech and tech not in melody_mod.TECHNIQUES):
                    raise APIError(400, "不支持的吉他技法")
                op = dict(ops.get(str(i)) or {})
                op["tech"] = tech
                ops[str(i)] = op
            elif body.get("midi") is not None:
                try:
                    m = int(body["midi"])
                except Exception:
                    raise APIError(400, "音高必须是整数 MIDI 号")
                if m < 21 or m > 108:
                    raise APIError(400, "音高超出范围（A0–C8）")
                op = dict(ops.get(str(i)) or {})
                if m == int(base["midi"]):
                    op.pop("midi",None)
                else:
                    op["midi"] = m
                if op:
                    ops[str(i)] = op
                else:
                    ops.pop(str(i), None)
            else:
                raise APIError(400, "没有可执行的修改")
        write_json_atomic(d / "melody_overrides.json", {"ops": ops})
        return self.send_json(api_melody(sid))

    def api_reanalyze(self, sid):
        d = song_dir(sid)
        if not (d / "meta.json").exists():
            raise APIError(404, "曲库里没有这首歌")
        # 重新分析后旋律下标会变，旧的旋律结果和手动纠错一起清掉
        for fn in ("melody.json", "melody_overrides.json"):
            fp = d / fn
            if fp.exists():
                try:
                    fp.unlink()
                except Exception:
                    pass
        with JOB_LOCK:
            busy = sid in JOB_RUNNING or sid in JOB_PENDING
        if busy:
            raise APIError(409, "正在分析中，不用重复点")
        old = d / "analysis.json"
        if old.exists():
            old.unlink()
        write_json_atomic(d / "progress.json", {"stage": "queued", "percent": 0, "message": "重新排队分析…", "elapsed": 0})
        enqueue(sid)
        return self.send_json({"ok": True})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def watch_desktop_owner(srv, owner_file):
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    unattended = 0
    while True:
        time.sleep(1)
        running = False
        try:
            pid = int(owner_file.read_text(encoding="ascii"))
            handle = kernel.OpenProcess(0x00100000, False, pid)
            if handle:
                try:
                    running = kernel.WaitForSingleObject(handle, 0) == 258
                finally:
                    kernel.CloseHandle(handle)
        except (OSError, ValueError):
            pass
        with JOB_LOCK:
            busy = bool(JOB_PENDING or JOB_RUNNING)
        unattended = 0 if running or busy else unattended + 1
        if unattended >= 3:
            srv.shutdown()
            return


def main(desktop=False):
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8770)
    ap.add_argument("--host", default="127.0.0.1")
    args = ap.parse_args()
    srv = Server((args.host, args.port), Handler)
    SONGS_DIR.mkdir(parents=True, exist_ok=True)
    seed_library()
    recover_jobs()
    threading.Thread(target=worker_loop, daemon=True).start()
    threading.Thread(target=_measure_venv, daemon=True).start()
    owner_file = os.environ.get("DETAP_OWNER_FILE")
    if owner_file and sys.platform == "win32":
        threading.Thread(target=watch_desktop_owner, args=(srv, Path(owner_file)), daemon=True).start()
    if desktop:
        import webbrowser
        webbrowser.open(f"http://{args.host}:{srv.server_port}/")
    print(f"扒谱练习台（本地 Web MVP）已启动: http://{args.host}:{args.port}", flush=True)
    print("按 Ctrl+C 停止。", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")


if __name__ == "__main__":
    main()
