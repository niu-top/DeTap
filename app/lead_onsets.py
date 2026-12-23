"""Decode a lead line when the eighth-note grid has insufficient evidence."""
from bisect import bisect_right

import numpy as np
from scipy.signal import find_peaks

from fingering import plan


def note_candidates(notes, onsets, frame_seconds, strings, capo):
    low = min(strings)+capo-21
    high = min(notes.shape[1],max(strings)+24-21+1)
    events = []
    release = max(2,round(.075/frame_seconds))
    for col in range(low,high):
        amplitude = notes[:,col]
        onset = onsets[:,col]
        peaks = find_peaks(onset,height=.38,distance=max(1,round(.075/frame_seconds)),prominence=.13)[0]
        for frame in peaks:
            end = min(len(amplitude),frame+release)
            after = float(np.mean(amplitude[frame+1:end]))
            before = float(np.mean(amplitude[max(0,frame-10):max(1,frame-3)]))
            attack = float(onset[frame])
            if after<.23 or (before>.28 and after-before<.07 and attack<.66):
                continue
            midi = col+21
            register = np.clip((midi-57)*.009,-.18,.04)
            score = float(.44*attack+.40*after+.22*(after-before)+register)
            if score<.31:
                continue
            # Compensate for the transcription model's onset peak latency.
            time = max(0,frame*frame_seconds-.018)
            events.append((time,midi,score))
    return sorted(events)


def melody_events(candidates):
    """Find a high-confidence non-overlapping path and penalize large leaps."""
    scores = []
    parents = []
    best_at = []
    times = [event[0] for event in candidates]
    for i,(time,midi,confidence) in enumerate(candidates):
        eligible = bisect_right(times,time-.065,hi=i)
        previous = -1
        score = 0.0
        pool = list(range(max(0,eligible-24),eligible))
        if eligible:
            pool.append(best_at[eligible-1])
        for j in pool:
            old_time,old_midi,_ = candidates[j]
            leap = max(0,abs(midi-old_midi)-5)*.017
            trial = scores[j]-leap*min(1,.32/max(.01,time-old_time))
            if trial>score:
                score,previous = trial,j
        scores.append(score+confidence-.21)
        parents.append(previous)
        best_at.append(i if i==0 or scores[i]>scores[best_at[-1]] else best_at[-1])
    if not best_at:
        return []
    path = []
    index = best_at[-1]
    while index>=0:
        path.append(candidates[index])
        index = parents[index]
    return path[::-1]


def decode_onsets(notes, onsets, frame_seconds, duration, strings, capo, bpm):
    events = melody_events(note_candidates(notes,onsets,frame_seconds,strings,capo))
    # Short examples can contain just a few clearly picked notes.
    if len(events)<6 and (duration>8 or not any(score>=.55 for _,_,score in events)):
        return None
    # Estimated score grid is used for MusicXML. The displayed and played onset
    # remains the original detection, even if it is off the grid.
    subdivision = 15/bpm
    times = np.array([t for t,_,_ in events])
    weights = np.array([score for _,_,score in events])
    phase = np.sum(weights*np.exp(2j*np.pi*times/subdivision))
    origin = float(np.angle(phase)*subdivision/(2*np.pi))%subdivision
    slots = {}
    for time,midi,score in events:
        if time>=duration:
            continue
        slot = max(0,round((time-origin)/subdivision))
        if slot not in slots or slots[slot][2]<score:
            slots[slot] = (time,midi,score)
    groups = []
    if not slots:
        return None
    for start in range(0,max(slots)+1,8):
        beats = []
        index = start
        while index<start+8:
            if index in slots:
                t,midi,score = slots[index]
                until = next((i for i in range(index+1,start+8) if i in slots),start+8)
                a = max(0, round(t/frame_seconds))
                end = min(len(notes),round((t+(until-index)*subdivision)/frame_seconds))
                tail = notes[a:end,midi-21]
                released = np.flatnonzero(
                    (tail[2:]<.19)&(tail[1:-1]<.19)&(tail[:-2]<.19)
                )
                held = (released[0]+1)*frame_seconds if len(released) else len(tail)*frame_seconds
                desired = max(1,min(until-index,round(held/subdivision)))
                units = next(n for n in (8,6,4,3,2,1) if n<=desired)
                beats.append(dict(t=round(t,3),d=units,k='n',p=[],_notes=[midi],weak=score<.43))
                index += units
            else:
                limit = next((i for i in range(index+1,start+8) if i in slots),start+8)
                rest = limit-index
                units = next(n for n in (8,6,4,3,2,1) if n<=rest)
                time = origin+index*subdivision
                if limit in slots:
                    time = min(time,slots[limit][0]-.001)
                if beats:
                    time = max(time,beats[-1]['t']+.001)
                beats.append(dict(t=round(max(0,time),3),d=units,k='r',p=[],weak=False))
                index += units
        groups.append(dict(shape='?',beats=beats))
    plan(groups,strings,capo)
    return bpm,groups


def choose_lead(grid, onsets):
    if grid is None:
        return onsets
    if onsets is None:
        return grid
    grid_count = sum(b['k']=='n' for g in grid[1] for b in g['beats'])
    onset_count = sum(b['k']=='n' for g in onsets[1] for b in g['beats'])
    # A well-supported grid can resolve extra attacks from other instruments.
    return grid if onset_count>grid_count*1.12 else onsets
