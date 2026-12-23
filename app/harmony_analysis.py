"""Estimate chord spans and key from the transcription model's pitch activations."""
import numpy as np
from scipy.ndimage import uniform_filter1d
from scipy.signal import find_peaks

NAMES = 'C Db D Eb E F Gb G Ab A Bb B'.split()
TEMPLATES = {'': (0, 4, 7), 'm': (0, 3, 7), 'dim': (0, 3, 6),
             '7': (0, 4, 7, 10), 'm7': (0, 3, 7, 10), 'maj7': (0, 4, 7, 11)}
MAJOR = (0, 2, 4, 5, 7, 9, 11)
MINOR = (0, 2, 3, 5, 7, 8, 10)
PROFILES = ([6.35,2.23,3.48,2.33,4.38,4.09,2.52,5.19,2.39,3.66,2.29,2.88],
            [6.33,2.68,3.52,5.38,2.6,3.53,2.54,4.75,3.98,2.69,3.34,3.17])


def normalize(rows):
    return rows / np.maximum(rows.sum(axis=-1, keepdims=True), 1e-7)


def pitch_evidence(notes, frame_seconds, duration):
    activations = notes[:round(duration/frame_seconds)]
    midi = np.arange(notes.shape[1])+21
    pitch_classes = np.eye(12)[midi % 12]
    salience = np.maximum(activations-.23,0)
    upper = salience @ pitch_classes
    low = salience[:, (midi>=29)&(midi<=52)]
    held = uniform_filter1d(low,max(1,round(.64/frame_seconds)),axis=0,mode='nearest')
    strong = held>.12
    first = np.argmax(strong,axis=1)
    near_lowest = abs(np.arange(low.shape[1])[None,:]-first[:,None])<=3
    bass = (held*near_lowest*strong.any(axis=1,keepdims=True)) @ pitch_classes[(midi>=29)&(midi<=52)]
    window = max(1, round(.42/frame_seconds))
    stride = max(1,round(.074/frame_seconds))
    upper = uniform_filter1d(upper,window,axis=0,mode='nearest')[::stride]
    bass = uniform_filter1d(bass,window,axis=0,mode='nearest')[::stride]
    strength = uniform_filter1d(salience.max(axis=1),max(1,round(.15/frame_seconds)),mode='nearest')[::stride]
    return upper,bass,strength,stride*frame_seconds


def analyze_harmony(notes, onsets, frame_seconds, duration, capo):
    upper,bass,strength,step = pitch_evidence(notes,frame_seconds,duration)
    top = normalize(upper)
    low = normalize(bass) * np.minimum(1,bass.sum(1,keepdims=True)/.35)
    tonal = normalize(upper.sum(0)+.55*bass.sum(0))
    profile = np.array(PROFILES)
    profile -= profile.mean(axis=1,keepdims=True)
    profile /= np.linalg.norm(profile,axis=1,keepdims=True)
    roots = np.repeat(np.arange(12),len(TEMPLATES))
    qualities = list(TEMPLATES)*12
    masks = np.zeros((len(roots),12))
    thirds = np.zeros(len(roots),int)
    for j,(root,quality) in enumerate(zip(roots,qualities)):
        members = TEMPLATES[quality]
        masks[j,(root+np.array(members))%12] = 1
        thirds[j] = (root+members[1])%12

    fit = top @ masks.T + 2.25*low[:,roots] + .15*top[:,thirds]
    for j,(root,quality) in enumerate(zip(roots,qualities)):
        if len(TEMPLATES[quality])==4:
            seventh = (root+TEMPLATES[quality][-1])%12
            fit[:,j] -= .24 + .38*np.maximum(0,.17-top[:,seventh])
        if quality=='dim':
            fit[:,j] -= .08
    fit[strength<.10] = -1
    # Score each mode using the full pitch distribution and the best compatible
    # chords. This leaves relative keys close when a fragment has no cadence.
    key_scores = []
    priors = []
    for minor,degrees in enumerate((MAJOR,MINOR)):
        for tonic in range(12):
            scale = (tonic+np.array(degrees))%12
            out_of_scale = masks[:,np.setdiff1d(np.arange(12),scale)].sum(1)
            prior = .13*(out_of_scale==0)-.12*out_of_scale
            prior += .035*(roots==tonic)
            priors.append(prior)
            active = strength>=.10
            chord_score = np.max(fit[active]+prior,axis=1).mean() if active.any() else 0
            key_scores.append(.75*tonal @ np.roll(profile[minor],tonic)
                              + .85*tonal[scale].sum()+.52*chord_score)
    order = np.argsort(key_scores)[::-1]
    key = int(order[0]) if np.count_nonzero(strength>=.10)>=8 else -1
    alternate = int(order[1]) if key>=0 and key_scores[key]-key_scores[order[1]]<.035 else -1
    # Reward continuity and make the silent state mandatory without note evidence.
    fit += priors[key] if key>=0 else 0
    silence = strength<.10
    fit = np.column_stack((fit,np.where(silence,2.0,-.16)))
    fit[silence,:-1] = -3
    states = fit.shape[1]
    transitions = np.full((states,states),-.70)
    transitions[:-1,-1] = -.20
    transitions[-1,:-1] = -.20
    np.fill_diagonal(transitions,0)
    back = np.empty((len(fit),states),int)
    value = fit[0]
    for i,row in enumerate(fit[1:],1):
        paths = value[:,None]+transitions
        back[i] = paths.argmax(axis=0)
        value = row+paths.max(axis=0)
    state = int(value.argmax())
    decoded = [state]
    for i in range(len(fit)-1,0,-1):
        state = back[i,state]
        decoded.append(state)
    decoded.reverse()
    spans = []
    for i,state in enumerate(decoded):
        if i and state==decoded[i-1]:
            continue
        name = '?' if state==states-1 else NAMES[(roots[state]-capo)%12]+qualities[state]
        spans.append((i*step,name))
    stable = []
    for i,(start,name) in enumerate(spans):
        end = spans[i+1][0] if i+1<len(spans) else duration
        previous = stable[-1][1] if stable else '?'
        if name!='?' and end-start<.45:
            name=previous
        if not stable or name!=previous:
            stable.append((start,name))
    low_onsets = onsets[:,8:32]*np.sqrt(notes[:,8:32])
    for i,(start,name) in enumerate(stable):
        if i==0 or name=='?':
            continue
        root = (NAMES.index(name[:2] if len(name)>1 and name[1]=='b' else name[0])+capo)%12
        begin = max(0, round((start-.24)/frame_seconds))
        end = min(len(low_onsets),round((start+.24)/frame_seconds))
        matching = (np.arange(29,53)%12)==root
        salience = low_onsets[begin:end,matching].max(axis=1)
        peaks = find_peaks(salience,height=.43,prominence=.08)[0]
        if len(peaks):
            attacks = (begin+peaks)*frame_seconds-.02
            snapped = attacks[np.argmin(abs(attacks-start))]
            lower = stable[i-1][0]+.07
            upper = stable[i+1][0]-.07 if i+1<len(stable) else duration
            if lower<snapped<upper:
                stable[i] = (float(snapped),name)
    return key,alternate,stable


def chord_labels(groups, spans, duration=None):
    starts = [s[0] for s in spans]
    times = [g['beats'][0]['t'] for g in groups]
    edges = times[1:] + ([duration if duration is not None else times[-1]+.5] if times else [])
    labels = []
    for start,end in zip(times,edges):
        # Select the chord occupying most of the group. Midpoint lookup alone
        # magnifies small errors near a bass change.
        idx = max(0,int(np.searchsorted(starts,start,side='right'))-1)
        before_first = min(end,starts[0])-start if starts else end-start
        weights = {'?':before_first} if before_first>0 else {}
        while idx<len(starts) and starts[idx]<end:
            boundary = starts[idx+1] if idx+1<len(starts) else end
            weight = min(end,boundary)-max(start,starts[idx])
            name = spans[idx][1]
            if weight>0:
                weights[name] = weights.get(name,0)+weight
            idx += 1
        labels.append(max(weights,key=weights.get) if weights else '?')
    return labels
