"""Local agent interface. Default is read-only. --run ingests only the local inbox."""
import argparse
import json
import os
import sqlite3
import subprocess
import sys
import review


def briefing(db, cid=None):
    cases = []
    archived=set()
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='archived_cases'").fetchone():
        archived={r[0] for r in db.execute('SELECT case_id FROM archived_cases')}
    for row in db.execute('SELECT * FROM cases ORDER BY id'):
        if cid is not None and row['id'] != cid:
            continue
        if cid is None and (row['id'] in archived or row['state'] in ('answered','declined')):
            continue
        info = json.loads(row['review'])
        item = {k: row[k] for k in ('id', 'channel', 'state', 'color', 'created')}
        item.update(subject_channel=info.get('subject_channel',row['channel']),title=info.get('title'), needs_review=not info,
                    question=info.get('missing'), seconds=row['seconds'])
        if 'screen_run' in info and row['color']=='orange':
            item.update(stage='transcript_only',needs_audio=True,priority=info.get('priority'))
        if cid is not None and row['id'] in archived:
            item['archived']=True
        ctx=info.get('context',{})
        if ctx:
            item['context_state']=ctx['state']
        item['next']=review.next_step(row,info)
        if cid is not None:
            folder = review.DATA / row['digest']
            item.update(review=info, audio=str(folder/'audio.wav'), transcript=str(folder/'draft.srt'),
                        sources=[x[0] for x in db.execute("SELECT url FROM sources WHERE case_id=? AND url<>''",(cid,))],
                        history=[dict(x) for x in db.execute('SELECT at,action,note FROM history WHERE case_id=? ORDER BY rowid',(cid,))])
        cases.append(item)
    if cid is not None and not cases:
        raise ValueError('Unknown case')
    queue={}
    for item in cases:
        queue.setdefault(item['next'],[]).append(item['id'])
    return dict(cases=cases, queues=queue, archived_count=len(archived), failures=[dict(x) for x in db.execute('SELECT * FROM attempts')],
                report=str(review.DATA/'report.html'))


def main():
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    group=parser.add_mutually_exclusive_group()
    group.add_argument('--run',action='store_true')
    group.add_argument('--case',type=int)
    args=parser.parse_args()
    path=review.DATA/'cases.sqlite'
    if not path.is_file():
        sys.exit('Missing local DB. Check project directory and Setup.command.')
    db=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)
    db.row_factory=sqlite3.Row
    before={x[0] for x in db.execute('SELECT id FROM cases')}
    result={}
    code=0
    if args.run:
        inbox=review.ROOT/'inbox.txt'
        if not inbox.is_file():
            sys.exit('Missing inbox.txt')
        count=sum(bool(s.strip()) and not s.lstrip().startswith('#') for s in inbox.read_text().splitlines())
        p=subprocess.run([sys.executable,str(review.ROOT/'review.py'),'batch',str(inbox)],
                         stdout=sys.stderr)
        code=p.returncode
        result.update(input_lines=count, batch_ok=(code==0),
                      added=[x[0] for x in db.execute('SELECT id FROM cases') if x[0] not in before])
    if args.case is None and db.execute("SELECT 1 FROM sqlite_master WHERE name='discovery_runs'").fetchone():
        from discovery.collect import coverage
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='daily_runs'").fetchone():
            last=db.execute('SELECT id,ends FROM discovery_runs JOIN daily_runs ON id=run ORDER BY id DESC LIMIT 1').fetchone()
        else:
            last=db.execute('SELECT id,ends FROM discovery_runs ORDER BY id DESC LIMIT 1').fetchone()
        if last:
            result['discovery']=dict(run=last[0],ends=last[1],coverage=coverage(db,last[0]))
    result.update(briefing(db,args.case))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    db.close()
    return code


if __name__=='__main__':
    try:
        sys.exit(main())
    except (ValueError, OSError, sqlite3.Error) as exc:
        sys.exit(str(exc))
