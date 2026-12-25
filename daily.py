"""One resumable daily cycle for a local coordinator and a browser agent."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
from zoneinfo import ZoneInfo

import morning
import review
from discovery import collect


def doctor():
    status = {t: bool(shutil.which(t)) for t in ('yt-dlp','ffmpeg','whisper-cli')}
    for name in ('cases.sqlite','ggml-small.bin'):
        f=review.DATA/name
        status[name]=f.is_file() and f.stat().st_size>0
    try:
        import audio_signals
        status['audio_signals']=True
    except ImportError:
        status['audio_signals']=False
    status['inbox']=(review.ROOT/'inbox.txt').is_file()
    for hostname in ('api.x.com','video.twimg.com'):
        try:
            socket.getaddrinfo(hostname,443)
            status['dns:'+hostname]=True
        except OSError:
            status['dns:'+hostname]=False
    return status


def begin(db,now):
    collect.init(db)
    db.execute('CREATE TABLE IF NOT EXISTS daily_runs(day TEXT PRIMARY KEY, run INTEGER UNIQUE REFERENCES discovery_runs)')
    db.execute('CREATE TABLE IF NOT EXISTS daily_baselines(run INTEGER PRIMARY KEY REFERENCES discovery_runs, last_id INTEGER NOT NULL)')
    day=now.astimezone(ZoneInfo('Asia/Jerusalem')).date().isoformat()
    old=db.execute('SELECT run FROM daily_runs WHERE day=?',(day,)).fetchone()
    if old:
        return old[0]
    config=review.DATA/'discovery-sources.json'
    if not config.is_file():
        config=review.ROOT/'config/sources.example.json'
    run=collect.plan(db,now.astimezone(timezone.utc).replace(microsecond=0),json.loads(config.read_text()))
    with db:
        db.execute('INSERT INTO daily_runs VALUES(?,?)',(day,run))
        db.execute('INSERT INTO daily_baselines SELECT ?,coalesce(max(id),0) FROM cases',(run,))
    return run


def advance(db,run,records=None):
    if not db.execute('SELECT 1 FROM daily_runs WHERE run=?',(run,)).fetchone():
        raise ValueError('Not a daily run')
    collect.init(db)
    if records is not None:
        collect.record(db,run,records)
    pending=[dict(r) for r in db.execute("""SELECT job,query,channel FROM discovery_search
        WHERE run=? AND state='pending' ORDER BY job""",(run,))]
    if not pending:
        collect.ingest(db,run)
    counts=dict(db.execute('SELECT state,count(*) FROM discovery_results WHERE run=? GROUP BY state',(run,)))
    coverage=collect.coverage(db,run)
    missing=sum(ch['searches'].get(k,0) for ch in coverage.values() for k in ('login','failed'))
    depth=collect.measure.summary(db,run)
    state=('waiting_for_browser' if pending else 'partial' if missing or depth['gaps'] or counts.get('failed') or counts.get('conflict')
           else 'collected')
    ends=db.execute('SELECT ends FROM discovery_runs WHERE id=?',(run,)).fetchone()[0]
    return dict(run=run,ends=ends,collection=state,pending=pending,coverage=coverage,
                depth=depth,search_failures=missing,results=counts)


def main():
    os.umask(0o077)
    parser=argparse.ArgumentParser()
    parser.add_argument('--check',action='store_true')
    parser.add_argument('--resume',type=int)
    parser.add_argument('--observations',type=Path)
    args=parser.parse_args()
    if args.check:
        status=doctor()
        print(json.dumps(status))
        return int(not all(status.values()))
    if not (review.DATA/'cases.sqlite').is_file() or not (review.ROOT/'inbox.txt').is_file():
        parser.error('Missing local queue. Check project folder.')
    if args.observations and not args.resume:
        parser.error('Supply --resume RUN with observations')
    db=review.connect()
    run=args.resume if args.resume is not None else begin(db,datetime.now(timezone.utc))
    before={r[0] for r in db.execute('SELECT id FROM cases')}
    records=collect.observations(json.loads(args.observations.read_text())) if args.observations else None
    summary=advance(db,run,records)
    manual=subprocess.run([sys.executable,str(review.ROOT/'review.py'),'batch',str(review.ROOT/'inbox.txt')],
                          stdout=sys.stderr)
    summary.update(morning.briefing(db))
    summary['added_this_call']=[r[0] for r in db.execute('SELECT id FROM cases') if r[0] not in before]
    summary['added_this_cycle']=collect.cycle_additions(db,run)
    summary['inbox_ok']=manual.returncode==0
    print(json.dumps(summary,ensure_ascii=False,indent=2))
    return int(manual.returncode!=0 or summary['collection']=='partial')


if __name__=='__main__':
    try:
        sys.exit(main())
    except (ValueError,OSError,sqlite3.Error) as error:
        sys.exit(str(error))
