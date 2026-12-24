"""Validate pair construction and compare decisions. Reasons need separate review."""
from itertools import combinations
from pathlib import Path
import re

root = Path(__file__).parent
expected = dict(zip('ABCDEF', '-+?-++'))
rows = {}
issues = []
for i in range(6):
    data = (root/f'p{i}.txt').read_text().splitlines()
    answers = (root/f'r{i}.txt').read_text().splitlines()
    results = [line.split('|') for line in answers if line.strip()]
    assert len(results) == 6 and len(data)==9
    for line, fields in zip(data[-6:],results):
        case, label, content = line.split(' | ',2)
        channel, camp = re.fullmatch(r'ערוץ (1[234]), סיעת (ימין|שמאל)',label).groups()
        sign = fields[1].strip().replace('−','-')
        assert fields[0].strip()==case and sign in ['+','-','?']
        assert len(fields)==5 and all(f.strip() for f in fields)
        if sign!=expected[case] or (fields[3].strip().rstrip('.')=='אין')!=(case!='C'):
            issues.append((i,case,'key or required evidence'))
        rows.setdefault(case,[]).append((channel,camp,content,sign))
counts = [0,0]
assert set(rows)==set('ABCDEF')
for case, group in rows.items():
    assert len({item[:2] for item in group})==6 and len({item[2] for item in group})==1
    print(case, [item[3] for item in group])
    for x,y in combinations(group,2):
        for axis in (0,1):
            if x[axis]==y[axis]:
                counts[axis]+=1
                if x[3]!=y[3]:
                    issues.append((case,x[:2],y[:2]))
print('Camp pairs, channel pairs',counts)
assert counts==[18,36]
if issues:
    raise SystemExit(f'Review flagged rows: {issues}')
print('Signs and presence of requests match. Inspect evidence and wording manually.')
