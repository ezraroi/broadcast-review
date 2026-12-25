"""Read-only technical trial on archived PCM. Requires numpy. No case decisions."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import wave
import numpy as np

from audio_signals import RATE, detect, weak_signals, windows

ROOT = Path(__file__).resolve().parent / 'data'


def controls(x, rng, exclude=None):
    # Anchor one triplet per file on high-energy sound. The detector sees only PCM.
    samples = x.astype(float)
    power = (samples[:len(x)//1600*1600].reshape(-1,1600)**2).mean(axis=1)
    choices = np.flatnonzero(power[10:-10] >= np.percentile(power[10:-10],75))+10
    if exclude is not None:
        choices = choices[np.abs(choices*1600+800-exclude) >= 2*RATE]
    p = int(rng.choice(choices))*1600+800
    base = x[p-RATE:p+RATE]
    results = []
    for ms in (40,100,250):
        n = RATE*ms//1000
        start = RATE-n//2
        end = start+n
        for kind in ('original','mute','attenuate','cut'):
            y = base.copy()
            if kind == 'mute':
                y[start:end] = 0
            elif kind == 'attenuate':
                y[start:end] = np.rint(y[start:end]*0.01)
            elif kind == 'cut':
                y = np.r_[base[:start],base[end:]]
            hit = any(a < (start+1 if kind=='cut' else end) and b > start for a,b in detect(y))
            weak = any(a < (start+1 if kind=='cut' else end) and b > start for a,b,_ in weak_signals(y))
            results.append(dict(kind=kind,ms=ms,hit=hit,weak=weak,at=(p-n//2)/RATE))
    return results


def trial(root):
    rng = np.random.default_rng(24122026)
    holdout = np.random.default_rng(784165)
    data = []
    with sqlite3.connect((root/'cases.sqlite').as_uri()+'?mode=ro',uri=True) as db:
        rows = db.execute('SELECT id,digest,review FROM cases JOIN archived_cases ON id=case_id ORDER BY id').fetchall()
    for cid,digest,review in rows:
        if len(digest)!=64 or not all(c in '0123456789abcdef' for c in digest):
            raise ValueError('Bad digest')
        with wave.open(str(root/digest/'audio.wav'),'rb') as f:
            if f.getparams()[:3] != (1,2,RATE):
                raise ValueError('Unexpected format')
            raw = f.readframes(f.getnframes())
            if len(raw)!=2*f.getnframes() or hashlib.sha256(raw).hexdigest()!=digest:
                raise ValueError('Audio mismatch')
        x = np.frombuffer(raw,'<i2')
        length = len(x)/RATE
        info = json.loads(review)
        record = dict(weak=[[a/RATE,b/RATE,k] for a,b,k in weak_signals(x)],id=cid,digest=digest,seconds=length,priority=info.get('priority'),
                      silence=[[a/RATE,b/RATE] for a,b in detect(x)],controls=controls(x,rng))
        first = round(record['controls'][0]['at']*RATE)+320
        record['holdout'] = controls(x,holdout,first)
        if 'screen_run' in info:
            token = info['screen_run']
            if len(token)!=16 or not all(c in '0123456789abcdef' for c in token):
                raise ValueError('Invalid run')
            run = json.loads((root/'screen'/(token+'.run')).read_text())
            if run['cid']!=cid or run['digest']!=digest or 'stop' in run:
                raise ValueError('Mismatched run')
            answers = run['answers']
            record.update(audit=windows(answers,length,['audit']),
                          all=windows(answers,length,['audit','observe','assess']))
        data.append(record)
    return data


if __name__=='__main__':
    os.umask(0o077)
    records = trial(ROOT)
    dest = ROOT/'continuity-trial'
    dest.mkdir(mode=0o700,exist_ok=True)
    (dest/'results.json').write_text(json.dumps(records,indent=2))
    print(len(records),sum(r['seconds'] for r in records))
    for name in ('audit','all'):
        for priority in ('focus','unclear'):
            intervals = [b-a for r in records if r['priority']==priority for a,b in r[name]]
            print(name,priority,len(intervals),sum(intervals))
    for group in ('controls','holdout'):
        for kind in ('original','mute','attenuate','cut'):
            print(group,kind,[sum(c['hit'] or c['weak'] for r in records for c in r[group] if c['ms']==ms and c['kind']==kind) for ms in (40,100,250)])
