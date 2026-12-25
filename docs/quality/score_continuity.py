"""Check locked fictional results, independent of live cases."""
from collections import Counter
from pathlib import Path
import hashlib
import json

ROOT = Path(__file__).resolve().parent


def read(name):
    return json.loads((ROOT / (name + '.json')).read_text())


def require(ok, message):
    if not ok:
        raise ValueError(message)


def main():
    for line in (ROOT / 'continuity-lock.sha256').read_text().splitlines():
        digest, name = line.split()
        require(hashlib.sha256((ROOT / name).read_bytes()).hexdigest() == digest, name)
    pairs = [('e8b64a','afe291'), ('35cf7d','72ca40'), ('4bf936','bc2859'), ('a10cf7','df3218')]
    check_cases('continuity', 'result', pairs)
    check_cases('continuity', 'repeat', pairs)
    check_cases('track', 'result', [('edab40b4','b40706c7'), ('eac7e440','c020c734')])
    for prefix in ('continuity', 'track'):
        check_regression(prefix)


def check_cases(prefix, output, pairs):
    cases = read(prefix + '-input')
    a, b, actual = [read(prefix + '-' + name) for name in ('a', 'b', output)]
    size = len(pairs) // 2 * 5
    require(len(cases) == len(a) == size and {r['id'] for r in cases} == a.keys() == b.keys() == actual.keys(), 'coverage')
    for row in cases:
        i = row['id']
        require(a[i][:5] == b[i][:5], 'key disagreement ' + i)
        require(a[i][2:4] == [row['start'], row['end']] and a[i][4] in row['evidence'], 'source ' + i)
        require(len(actual[i]) == 8 and actual[i][:5] == a[i][:5]
                and all(isinstance(s, str) and s.strip() for s in actual[i][5:]), 'result ' + i)
    for i, j in pairs:
        require(actual[i][:5] == actual[j][:5], 'swap ' + i)
    print('Matched', len(cases), 'pairs', len(pairs), Counter(v[0] for v in actual.values()))


def check_regression(prefix):
    print('Regression', prefix)
    old, rerun = read('screen-key-a'), read(prefix + '-regression')
    require(old.keys() == rerun.keys() and len(old) == 20, 'regression coverage')
    for i, v in rerun.items():
        require(len(v)==5 and all(v) and v[1] in ('continuous','gap','unknown'), i)
        if old[i][0] != v[0]:
            print(i, old[i][0], '->', v[0], v[1])
    for i in ('83e399ecb0', 'de6c8812d5'):
        require(rerun[i][:2] == ['audio','continuous'], i)
    require(rerun['b408dd4331'][:2] == ['context','gap'], 'missing negation')


if __name__ == '__main__':
    main()
