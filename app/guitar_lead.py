"""用 Basic Pitch 和 FretFlow 的单音解码器提取吉他旋律。"""
from functools import lru_cache
from pathlib import Path

import numpy as np
import onnxruntime as ort

from lead_decode import decode, refine_legato
from lead_onsets import choose_lead, decode_onsets

SAMPLE_RATE = 22050
FRAME = 256
STRINGS = [64, 59, 55, 50, 45, 40]


def annotate_techniques(notes, audio):
    """保留音高与起音，用转音前后的频率和拨弦瞬态核验连奏。"""
    beats = []
    candidates = []
    previous = None
    for note in notes:
        note.pop("tech", None)
        if previous is not None and note["start"]-previous["end"]>.09:
            beats.append({"k":"r","p":[],"t":previous["end"]})
        beat = {"k":"n","p":[],"_notes":[note["midi"]],"t":note["start"]}
        beats.append(beat)
        candidates.append(beat)
        previous = note
    if not candidates:
        return
    level = np.max(np.abs(audio),initial=0)
    if level<.001:
        return
    refine_legato([{"beats":beats}],audio/max(.02,level),SAMPLE_RATE,STRINGS,0)
    for note,beat in zip(notes,candidates):
        if beat.get("tech") and beat["p"]:
            note["tech"] = beat["tech"]


@lru_cache(maxsize=1)
def model():
    options = ort.SessionOptions()
    options.intra_op_num_threads = 3
    return ort.InferenceSession(
        str(Path(__file__).with_name("nmp.onnx")), options,
        providers=["CPUExecutionProvider"],
    )


def infer_activations(audio):
    """返回音高、起音的逐帧概率，供扒谱和诊断共用。"""
    level = np.max(np.abs(audio), initial=0)
    if level < .001:
        frames = max(1, (len(audio)+FRAME-1)//FRAME)
        return np.zeros((frames,88),dtype='f'),np.zeros((frames,88),dtype='f')
    audio = np.pad(audio / max(.02, level), (15*FRAME, 43844))
    step = 142*FRAME
    length = len(audio)-15*FRAME-43844
    outputs = []
    engine = model()
    for start in range(0, length, step):
        window = audio[start:start+43844].reshape(1, -1, 1)
        notes, onsets = engine.run(
            ["StatefulPartitionedCall:1", "StatefulPartitionedCall:2"],
            {"serving_default_input_2:0": window},
        )
        outputs.append((notes[0, 15:-15], onsets[0, 15:-15]))
    return tuple(map(np.vstack, zip(*outputs)))


def transcribe(audio, bpm=0):
    if np.max(np.abs(audio),initial=0)<.001:
        return []
    notes,onsets = infer_activations(audio)
    duration = len(audio)/SAMPLE_RATE
    frame_time = FRAME/SAMPLE_RATE
    grid = decode(notes, onsets, frame_time, duration, STRINGS, 0)
    attacks = decode_onsets(notes, onsets, frame_time, duration, STRINGS, 0, bpm or 100)
    result = choose_lead(grid, attacks)
    if result is None:
        return []
    tempo, groups = result
    beats = [beat for group in groups for beat in group["beats"]]
    events = []
    for index, beat in enumerate(beats):
        if beat["k"] != "n" or not beat["p"] or beat["t"] >= duration:
            continue
        start = beat["t"]
        end = min(duration, start+beat["d"]*15/tempo)
        if index+1<len(beats) and beats[index+1]["t"]>start:
            end = min(end, beats[index+1]["t"])
        if end>start:
            string, fret = beat["p"][0]
            events.append({"start": start, "end": end, "midi": beat["_notes"][0],
                           "suggested_string": string, "suggested_fret": fret})
    return events
