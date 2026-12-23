"""从原声独立判断持续低音与和弦，供用户在编辑时核对。"""
from math import gcd
from threading import Lock

import soundfile as sf
from scipy.signal import resample_poly

from guitar_lead import FRAME, SAMPLE_RATE, infer_activations
from harmony_analysis import NAMES, analyze_harmony

LOCK = Lock()
VERSION = 1
SHARP = "C C# D D# E F F# G G# A A# B".split()


def review_audio(original):
    samples,rate=sf.read(original,dtype="float32",always_2d=True)
    if not len(samples):
        return []
    mix=samples.mean(axis=1)
    if rate!=SAMPLE_RATE:
        common=gcd(rate,SAMPLE_RATE)
        mix=resample_poly(mix,SAMPLE_RATE//common,rate//common)
    notes,onsets=infer_activations(mix)
    duration=len(mix)/SAMPLE_RATE
    _,_,spans=analyze_harmony(notes,onsets,FRAME/SAMPLE_RATE,duration,0)
    out=[]
    for index,(start,name) in enumerate(spans):
        if name=="?":
            continue
        root=name[:2] if name[1:2]=="b" else name[:1]
        end=spans[index+1][0] if index+1<len(spans) else duration
        out.append({"start":round(start,3),"end":round(end,3),
                    "chord":SHARP[NAMES.index(root)]+name[len(root):]})
    return out
