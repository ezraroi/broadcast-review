"""Operator-only acoustic hints. Never infer speech or continuity from PCM levels."""
import hashlib
import wave
import numpy as np

RATE = 16000
PAD = 2


def detect(samples):
    # Exact digital silence, including unaligned boundaries. No inference about cause.
    transitions = np.flatnonzero(np.diff(np.r_[False, samples == 0, False]))
    return [(int(a), int(b)) for a, b in transitions.reshape(-1, 2) if b-a >= 80*RATE//1000]


def weak_signals(x):
    # 5 ms frames. A drop and recovery or a single sharp boundary merits inspection.
    hop = RATE//200
    blocks = x[:len(x)//hop*hop].astype(float).reshape(-1,hop)
    rms = np.sqrt(np.mean(blocks**2,axis=1))
    edges = np.flatnonzero(np.diff(np.r_[False,rms<80,False])).reshape(-1,2)
    hits = []
    for i,j in edges:
        if 6 <= j-i <= 80 and i>=8 and j+8<=len(rms):
            level = max(3,np.median(rms[i:j]))
            if min(np.median(rms[i-8:i]),np.median(rms[j:j+8])) > 18*level:
                hits.append((int(i*hop),int(j*hop),'low'))
    delta = np.abs(np.diff(x.astype(float)))
    high = np.flatnonzero(delta>2500)
    high = high[(high>=160)&(high<len(delta)-160)]
    sums = np.r_[0,np.cumsum(delta**2)]
    left = sums[high]-sums[high-160]
    right = sums[high+161]-sums[high+1]
    for k in high[delta[high]**2*160 > 100*np.maximum(left,right)]:
        hits.append((int(k),int(k+2),'jump'))
    return hits


def stamp(s):
    h,m,sec = s.replace(',','.').split(':')
    return int(h)*3600+int(m)*60+float(sec)


def windows(answers, length, roles):
    ranges = []
    for role in roles:
        start,end = map(stamp,answers[role]['times'].split(' --> '))
        if not 0 <= start < end <= length+0.05:
            raise ValueError('Invalid cue')
        ranges.append((max(0,start-PAD), min(length,end+PAD)))
    return merge_ranges(ranges)


def merge_ranges(ranges):
    merged = []
    for a,b in sorted(ranges):
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a,b])
    return merged


def inspect(path, row, answers, info):
    ranges = windows(answers, row['seconds'], ('observe','assess','audit'))
    for key in ('continuity','audio_request'):
        if info.get(key):
            ranges.append([info[key]['start'],info[key]['end']])
    with wave.open(str(path),'rb') as audio:
        if audio.getparams()[:3] != (1,2,RATE):
            raise ValueError('Unexpected audio format')
        raw = audio.readframes(audio.getnframes())
        if len(raw)!=2*audio.getnframes() or hashlib.sha256(raw).hexdigest()!=row['digest']:
            raise ValueError('Audio mismatch')
    x = np.frombuffer(raw,'<i2')
    hits = []
    # Preserve both flanks of events at overlapping cue boundaries.
    merged = merge_ranges(ranges)
    for a,b in merged:
        offset = max(0,round(a*RATE)-RATE)
        part = x[offset:round(b*RATE)+RATE]
        silence = detect(part)
        events = [(i,j,'silence') for i,j in silence]
        events.extend((i,j,k) for i,j,k in weak_signals(part)
                      if not any(i<v and j>u for u,v in silence))
        for i,j,kind in sorted(events):
            start,end=(i+offset)/RATE,(j+offset)/RATE
            if start<b and end>a:
                hits.append(dict(start=max(a,start),end=min(b,end),kind=kind))
    return dict(state='scanned',windows=merged,events=hits)
