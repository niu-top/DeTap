"""Physical fingering search and tentative same-string articulations."""
from itertools import product,combinations
from functools import lru_cache
import numpy as np

def span(points):
    f=[v for _,v in points if v]
    return max(f)-min(f) if f else 0

@lru_cache(4096)
def choices(pitches,strings,capo):
    """Maximize preserved pitches before minimizing difficulty. Input in confidence order."""
    options=[[(s,n-b-capo) for s,b in enumerate(strings,1) if 0<=n-b-capo<=min(20,24-capo)] for n in pitches]
    for size in range(len(options),0,-1):
        out=[]
        for indices in combinations(range(len(options)),size):
            for points in product(*(options[i] for i in indices)):
                if len(set(s for s,_ in points))<size or span(points)>3:continue
                if any(s<u and f+strings[s-1]<v+strings[u-1] for s,f in points for u,v in points):continue
                pressed=[v for s,v in points if v]
                pos=sum(pressed)/len(pressed) if pressed else 0
                cost=.095*pos+.28*span(points)**1.5+.08*len(pressed)+1.8*(sum(indices)-size*(size-1)/2)
                if size>1:cost+=.1*(max(s for s,_ in points)-min(s for s,_ in points))
                out.append((points,pos,cost))
        if out:return tuple(sorted(out,key=lambda a:a[2])[:14])
    return ()

def transition(a,b,dt):
    p,q=a[0],b[0]
    step=abs(a[1]-b[1]) if a[1] and b[1] else 0
    cost=(.19*step+.55*max(0,step-2)**2)*min(1,.30/max(.01,dt))
    if len(p)==len(q)==1:
        gap=abs(p[0][0]-q[0][0])
        cost+=.43*gap+.35*max(0,gap-1)
        if not gap and p[0][1] and q[0][1] and abs(p[0][1]-q[0][1])<=3:cost-=.28
    return cost-.16*len(set(p)&set(q))

def plan(groups,strings,capo=0,previous=None,linked=None):
    layers=[]
    prior=previous
    last=None
    if prior and prior['k']=='n':
        frets=[f for _,f in prior['p'] if f]
        last=[(tuple(map(tuple,prior['p'])),sum(frets)/max(1,len(frets)),0)]
    for b in (b for g in groups for b in g['beats']):
        if b['k']!='n':continue
        pitches=b.get('_notes') or [strings[s-1]+f+capo for s,f in b['p']]
        b['_notes']=list(dict.fromkeys(pitches))
        options=choices(tuple(b['_notes']),tuple(strings),capo)
        if not options:
            b.update(k='r',p=[],weak=True,omitted=len(pitches));continue
        links=[];layer=[]
        for points,pos,cost in options:
            if last:
                technique = linked.get(id(b)) if linked else None
                def path_cost(a):
                    move = transition(a,(points,pos),b['t']-prior['t'])
                    if technique:
                        s,f = points[0]
                        u,h = a[0][0]
                        if s!=u or (technique=='S' and min(f,h)==0):
                            move += 3.5
                    return a[2]+move
                score,idx=min((path_cost(a),k) for k,a in enumerate(last))
            else:score,idx=0,0
            layer.append((points,pos,cost+score));links.append(idx)
        layers.append((b,layer,links))
        prior=b;last=layer
    if not layers:return
    i=min(range(len(last)),key=lambda j:last[j][2])
    for b,layer,links in reversed(layers):
        b['p']=[list(a) for a in layer[i][0]]
        b['omitted']=len(b['_notes'])-len(b['p'])
        if b['omitted']:b['weak']=True
        i=links[i]

def articulation(x,sr,t,m1,m2,open_end,short_slide=False):
    """Short-time spectral ridge near the expected fundamentals. Returns candidates only."""
    width=int(sr*(.028 if short_slide else .048))//2
    centers=int(t*sr)+np.round(np.arange(-.104,.113,.008)*sr).astype(int)
    if centers[0]<width or centers[-1]+width>=len(x):return
    frames=x[centers[:,None]+np.arange(-width,width)]*np.hanning(width*2)
    freq=440*2**((np.array([m1,m2])-69)/12)
    # For low notes use the second harmonic for better pitch resolution.
    harmonic=2 if short_slide or min(freq)<220 else 1
    nfft=8192 if short_slide else 4096
    bins=np.arange(int(min(freq)*harmonic*.95*nfft/sr),int(max(freq)*harmonic*1.055*nfft/sr)+1)
    spec=np.abs(np.fft.rfft(frames,nfft))
    band=spec[:,bins];peak=band.max(1)
    if min(peak.max(),np.median(peak))<.02 or np.median(peak/spec.max(1).clip(.001))<.17:return
    track=69+12*np.log2(bins[band.argmax(1)]*sr/nfft/harmonic/440)
    delta=m2-m1
    phase=(track-m1)/delta
    if abs(np.median(track[:5])-m1)>.55 or abs(np.median(track[-5:])-m2)>.55:return
    if np.min(peak[5:-5])<.28*np.median(peak):return
    if np.sum(np.maximum(0,-np.diff(phase)))>1:return
    hi=spec[:,int(2400*nfft/sr):int(8500*nfft/sr)].sum(1)
    onset=hi[6:22].max()/(np.median(hi[:6])+.04*np.median(peak)+.01)
    middle=np.flatnonzero((phase>.17)&(phase<.83))
    if abs(delta)>=2 and not open_end and len(middle)>=(3 if short_slide else 5) and np.ptp(phase[middle])>(.18 if short_slide else .29) and onset<4:
        before_middle = max(0,middle[0]-1)
        if not short_slide or np.max(np.diff(phase[before_middle:middle[-1]+2]),initial=0)<.65:
            return 'S'
    if short_slide:return
    if len(middle)<=3 and abs(delta)<=3 and onset<1.8 and np.max(np.diff(phase))>.31:
        return 'H' if delta>0 else 'P'

def techniques(groups,x,sr,strings,capo):
    prev=None
    for b in (b for g in groups for b in g['beats']):
        b.pop('tech',None)
        if prev and b['k']=='n' and prev['k']=='n' and .095<b['t']-prev['t']<.48 and len(b['p'])==len(prev['p'])==1:
            s,f=b['p'][0];u,h=prev['p'][0]
            if s==u and 1<=abs(f-h)<=6:
                base=strings[s-1]+capo
                technique=articulation(x,sr,b['t'],base+h,base+f,min(h,f)==0)
                if technique:b.update(tech=technique,guess=True)
        prev=b
