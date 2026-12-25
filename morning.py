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
        if row['state'] in ('submitted','answered'):
            item['complaint_number']=row['complaint_number'] if 'complaint_number' in row.keys() else None
        item.update(subject_channel=info.get('subject_channel',row['channel']),title=info.get('title'), needs_review=not info,
                    question=info.get('missing'), seconds=row['seconds'])
        item['next']=review.next_step(row,info)
        if 'screen_run' in info and info.get('continuity'):
            item['continuity']=info['continuity']
        if 'screen_run' in info and row['color']=='orange':
            request=info.get('audio_request') if row['state']=='pending' else None
            import screening
            confirmed=screening.confirmed_window(row,info) is not None
            item.update(stage='audio_confirmed' if confirmed else 'transcript_only',
                        human_audio_confirmed=confirmed,needs_audio=bool(request),
                        audio_required_for_green=True,priority=info.get('priority'))
            if row['state']=='pending' and item['next']!='routine' and row['id'] not in archived:
                answers=screening.completed(info['screen_run'],row)
                item['audio_scan']=review.audio_scan(row,info,answers)
            if request:
                item['audio_request']=request
            elif item['next'] not in ('human','continuity') and cid is None:
                item['question']=info.get('context',{}).get('question') if item['next']=='context' else None
        if cid is not None and row['id'] in archived:
            item['archived']=True
        ctx=info.get('context',{})
        if ctx:
            item['context_state']=ctx['state']
            if ctx.get('question'):
                item['context_question']=ctx['question']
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
    requested=[item for item in cases if item.get('needs_audio')]
    listening=dict(ids=[item['id'] for item in requested],
                   playback_seconds=round(sum(item['audio_request']['end']-item['audio_request']['start']
                                              for item in requested),3),
                   scan_failures=[item['id'] for item in cases if item.get('audio_scan',{}).get('state')=='unavailable'])
    return dict(cases=cases, queues=queue, listening=listening, archived_count=len(archived), failures=[dict(x) for x in db.execute('SELECT * FROM attempts')],
                report=str(review.DATA/'report.html'))


def main():
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    group=parser.add_mutually_exclusive_group()
    group.add_argument('--run',action='store_true')
    group.add_argument('--case',type=int)
    group.add_argument('--snapshot',type=int,metavar='RUN')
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
    if args.snapshot is not None:
        db.execute('BEGIN')
    if args.case is None:
        discovery=review.latest_discovery(db)
        if discovery:
            result['discovery']=discovery
    if args.snapshot is not None:
        result['snapshot']=str(review.report(db,snapshot_run=args.snapshot))
    result.update(briefing(db,args.case))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    db.close()
    return code


if __name__=='__main__':
    try:
        sys.exit(main())
    except (ValueError, OSError, sqlite3.Error) as exc:
        sys.exit(str(exc))
