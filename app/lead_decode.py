"""Audio-only decoding for a regular single-note guitar lead."""
import numpy as np
from scipy.signal import find_peaks

from fingering import articulation, plan


def eighth_grid(notes, onsets, frame_time, manual_bpm=0):
    # Upper-register onsets reduce bass and drum influence in a mixed recording.
    salience = (onsets[:, 33:67] * np.sqrt(notes[:, 33:67])).max(axis=1)
    peaks = find_peaks(salience, height=.28, distance=max(1, round(.08/frame_time)))[0]
    if len(peaks) < 12:
        return None
    time = peaks * frame_time
    weights = salience[peaks] ** 2
    periods = np.array([30/manual_bpm]) if manual_bpm else np.arange(.167, .389, .00025)
    phase = np.exp(2j*np.pi*time / periods[:, None]) @ weights / weights.sum()
    idx = np.argmax(abs(phase))
    if abs(phase[idx]) < .55:
        return None
    step = float(periods[idx])
    origin = float(np.angle(phase[idx])*step/(2*np.pi) % step)
    return step, origin


def decode(notes, onsets, frame_time, duration, strings, capo, manual_bpm=0):
    grid = eighth_grid(notes, onsets, frame_time, manual_bpm)
    if grid is None:
        return None
    step, origin = grid
    # A model onset peak follows the signal attack by a fraction of a frame window.
    origin = (origin - .019) % step
    first = origin
    low = max(min(strings)+capo-21, 0)
    high = min(max(strings)+24-21+1, notes.shape[1])
    pitches = np.arange(low, high)
    register = np.clip((pitches+21-56)*.018, -.36, .04)
    groups = []
    previous = None
    for idx, time in enumerate(np.arange(first, duration-.025, step)):
        if idx % 4 == 0:
            groups.append({'shape': '?', 'beats': []})
        frame = round(time/frame_time)
        stop = max(2, round(step/frame_time))
        bed = notes[frame+2:frame+max(5, round(stop*.69)), low:high]
        if not len(bed):
            break
        sound = bed.mean(axis=0)
        attack = onsets[max(0, frame-3):frame+5, low:high].max(axis=0)
        before = notes[max(0, frame-10):max(1, frame-3), low:high].mean(axis=0)
        rise = np.maximum(0, sound-before)
        value = (.57*sound + .30*attack + .30*rise + register)
        value[sound < .16] = -1
        choice = int(np.argmax(value))
        pitch = choice+low+21
        strong = value[choice] >= .27
        change = rise[choice] > .12 or attack[choice] > .31
        same = previous is not None and previous.get('_notes') == [pitch]
        beats = groups[-1]['beats']
        if same and not change and sound[choice] > .26 and beats and previous is beats[-1]:
            previous['d'] += 2
            continue
        note = strong and (change or (not same and sound[choice] > .45))
        event = dict(t=round(float(time),3),d=2,k='n' if note else 'r',p=[],
                     _notes=[pitch] if note else [],weak=bool(note and value[choice]<.39))
        beats.append(event)
        previous = event
    for g in groups:
        units = sum(b['d'] for b in g['beats'])
        if 0 < units < 8:
            g['beats'].extend(dict(t=round(float(duration+i*step),3),d=2,k='r',p=[],weak=False)
                              for i in range((8-units)//2))
    groups = [g for g in groups if g['beats']]
    plan(groups, strings, capo)
    return round(30/step, 2), groups


def refine_legato(groups, audio, sample_rate, strings, capo):
    """Find possible legato before string assignment, then recheck its geometry."""
    links = {}
    previous = None
    for g in groups:
        for beat in g['beats']:
            if beat['k']=='n' and previous and previous['k']=='n':
                m,n = previous['_notes'][0],beat['_notes'][0]
                if 0 < abs(m-n) <= 5 and .11 < beat['t']-previous['t'] < .38:
                    votes = [articulation(audio,sample_rate,beat['t']+dt,m,n,False) for dt in (-.016,0,.016)]
                    result = next((kind for kind in ('S','H','P') if votes.count(kind)>=2),None)
                    if not result and abs(n-m)>=2:
                        short_votes = [articulation(audio,sample_rate,beat['t']+dt,m,n,False,short_slide=True)
                                       for dt in (-.016,0,.016)]
                        if short_votes.count('S')>=2:
                            result = 'S'
                    if result:
                        links[id(beat)] = result
            previous = beat
    if not links:
        return
    plan(groups,strings,capo,linked=links)
    previous = None
    for g in groups:
        for beat in g['beats']:
            beat.pop('tech',None)
            beat.pop('guess',None)
            kind = links.get(id(beat))
            if kind and previous['p'] and beat['p']:
                old,new = previous['p'][0],beat['p'][0]
                if old[0]==new[0] and (kind!='S' or min(old[1],new[1])>0):
                    beat.update(tech=kind,guess=True)
            previous = beat
