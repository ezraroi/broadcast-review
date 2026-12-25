"""Offline benchmark only. No access to the case database."""
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent

def read(name):
    return json.loads((ROOT / f'screen-{name}.json').read_text())

def require(condition, message):
    if not condition:
        raise ValueError(message)

def main():
    for line in (ROOT / 'screen-lock.sha256').read_text().splitlines():
        digest, name = line.split()
        require(hashlib.sha256((ROOT / name).read_bytes()).hexdigest() == digest, name)
    cases = read('input')
    seconds = {r['id']: r['seconds'] for r in cases}
    a, b = read('key-a'), read('key-b')
    require(len(cases) == len(seconds) == 20 and seconds.keys() == a.keys() == b.keys(), 'coverage')
    require(all(a[i][0] == b[i][0] for i in a), 'key disagreement')
    target = {i for i in a if a[i][0] == 'audio'}
    for name in ('old', 'new', 'repeat', 'format'):
        out = read(name)
        labels = ('focus','routine','unclear') if name == 'old' else ('audio','routine','context')
        require(out.keys() == a.keys() and all(len(v)==(5 if name=="format" else 4) and v[0] in labels and all(v) for v in out.values()), name)
        asked = {i for i in out if out[i][0] == labels[0]}
        gaps = {k: sum(out[i][0]!=out[j][0] for i,j,t in read('pairs') if t==k)
                for k in ('channel','camp')}
        print(name, dict(requests=len(asked), misses=sorted(target-asked), extra=sorted(asked-target),
                         seconds=sum(seconds[i] for i in asked), swaps=gaps,
                         route_errors=None if name=='old' else [i for i in a if a[i][0]!=out[i][0]]))
    x, y, z = map(read, ('extra-a','extra-b','overlap'))
    require(len(x)==5 and x.keys()==y.keys()==z.keys()=={r['id'] for r in read('extra')}, 'overlap coverage')
    require(all(x[i][:2]==y[i][:2] for i in x), 'overlap keys')
    print('overlap errors', [i for i in x if x[i][:2]!=z[i][:2] or not z[i][2:]])

if __name__ == '__main__':
    main()
