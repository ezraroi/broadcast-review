"""Browser-agent exchange. No login, cookies, or post text in the database."""
import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import wave
import sys
import review
from discovery import measure

CHANNELS = (12, 13, 14)
TERMS = ('', 'אמר בשידור', 'הטעיה', 'הסתה', 'התנצלות')


def init(db):
    measure.init(db)
    db.executescript("""
    CREATE TABLE IF NOT EXISTS discovery_runs(id INTEGER PRIMARY KEY, ends TEXT);
    CREATE TABLE IF NOT EXISTS discovery_search(
      run INTEGER REFERENCES discovery_runs, job TEXT, channel INTEGER,
      query TEXT, state TEXT DEFAULT 'pending', PRIMARY KEY(run,job));
    CREATE TABLE IF NOT EXISTS discovery_hits(
      run INTEGER, job TEXT, post TEXT, url TEXT, published TEXT, kind TEXT,
      PRIMARY KEY(run,job,post), FOREIGN KEY(run,job) REFERENCES discovery_search);
    CREATE TABLE IF NOT EXISTS discovery_results(
      run INTEGER, post TEXT, state TEXT, cid INTEGER REFERENCES cases,
      PRIMARY KEY(run,post));
    """)
    if 'broadcast' not in {r[1] for r in db.execute('PRAGMA table_info(discovery_hits)')}:
        db.execute('ALTER TABLE discovery_hits ADD COLUMN broadcast INTEGER')
        with db:
            db.execute("""UPDATE discovery_hits SET broadcast=(SELECT channel FROM discovery_search s
              WHERE s.run=discovery_hits.run AND s.job=discovery_hits.job) WHERE kind='clip'""")


def plan(db, end, accounts):
    aliases = json.loads((review.ROOT/'config/searches.json').read_text())
    start = end - timedelta(hours=48)
    dates = f'filter:videos since:{start.date()} until:{end.date()+timedelta(days=1)}'
    with db:
        run = db.execute('INSERT INTO discovery_runs(ends) VALUES(?)',(end.isoformat(),)).lastrowid
        for ch in CHANNELS:
            group = '('+' OR '.join(f'"{a}"' for a in aliases[str(ch)])+')'
            queries = [f'{group} {term} {dates}' for term in TERMS]
            for handle in accounts[str(ch)]:
                if not re.fullmatch('[a-zA-Z0-9_]{1,15}',handle):
                    raise ValueError('Invalid handle')
                queries.append(f'from:{handle} {dates}')
            for i,q in enumerate(queries):
                db.execute('INSERT INTO discovery_search(run,job,channel,query) VALUES(?,?,?,?)',
                           (run,f'{ch}-{i}',ch,q))
    return run


def record(db,run,records):
    # Old fixtures and local callers can still replay unmeasured observations.
    with db:
        if not isinstance(records,list):
            raise ValueError('Expected a list of observations')
        if records and isinstance(records[0],dict):
            if len(records)!=1:
                raise ValueError('Checkpoint one distinct query at a time')
            item=records[0]
            state,hits,stamps=measure.validate(item)
            job=item['job']
            jobs=db.execute("""SELECT job FROM discovery_search WHERE run=? AND query=(
                SELECT query FROM discovery_search WHERE run=? AND job=?)""",(run,run,job)).fetchall()
            if not jobs:
                raise ValueError('Unknown search')
            last=db.execute("""SELECT reason FROM discovery_attempts a JOIN discovery_search s
                USING(run,job) WHERE run=? AND query=(SELECT query FROM discovery_search
                WHERE run=? AND job=?) ORDER BY a.id DESC LIMIT 1""",(run,run,job)).fetchone()
            if last and last[0] not in measure.OK and state in ('sampled','complete'):
                for row in jobs:
                    _retry_partial(db,run,row[0],hits)
            db.execute("""INSERT INTO discovery_attempts(run,job,actor,reason,loaded,outside,missing,stamps)
                VALUES(?,?,?,?,?,?,?,?)""",(run,job,item['actor'],item['stop'],item['loaded'],
                item['outside'],item['missing'],json.dumps(stamps)))
            records=[(row[0],state,hits) for row in jobs]
        _store(db,run,records)


def _retry_partial(db,run,job,hits):
    # A retry may extend a partial sample but cannot silently erase prior evidence.
    if not db.execute("""UPDATE discovery_search SET state='pending'
            WHERE run=? AND job=? AND state='sampled'""",(run,job)).rowcount:
        return
    incoming={review.source(h[0])[0]:(datetime.fromisoformat(h[1].replace('Z','+00:00')),
              h[2],h[3] if len(h)==4 else None) for h in hits}
    for post,stamp,kind,ch in db.execute("""SELECT post,published,kind,broadcast
            FROM discovery_hits WHERE run=? AND job=?""",(run,job)):
        if incoming.get(post)!=(datetime.fromisoformat(stamp),kind,ch):
            raise ValueError('Retry must preserve previous observations')
    db.execute('DELETE FROM discovery_hits WHERE run=? AND job=?',(run,job))


def observations(data):
    if not isinstance(data,list) or len(data)!=1 or not isinstance(data[0],dict):
        raise ValueError('Expected one measured search. See docs/DISCOVERY.md')
    return data


def _store(db,run,records):
    end = datetime.fromisoformat(db.execute('SELECT ends FROM discovery_runs WHERE id=?',(run,)).fetchone()[0])
    for job,state,hits in records:
        if state not in ('sampled','complete','failed','login') or (hits and state in ('failed','login')):
            raise ValueError('Invalid search status')
        if db.execute("SELECT 1 FROM discovery_results WHERE run=?",(run,)).fetchone():
            raise ValueError("Ingest already started. Use a new run")
        if not db.execute("""UPDATE discovery_search SET state=? WHERE run=? AND job=?
                          AND state IN ('pending','failed','login')""",(state,run,job)).rowcount:
            raise ValueError('Unknown or completed job')
        for url,stamp,kind,*extra in hits:
            if kind=='clip':
                if len(extra)!=1 or extra[0] not in CHANNELS:
                    raise ValueError('Explicit broadcast channel required')
            elif extra:
                raise ValueError('Channel only for verified clips')
            key,link = review.source(url)
            when = datetime.fromisoformat(stamp.replace('Z','+00:00'))
            if when.tzinfo is None or not end-timedelta(hours=48)<=when<end:
                raise ValueError('Outside discovery window')
            if kind not in ('clip','uncertain','other'):
                raise ValueError('Invalid classification')
            db.execute('INSERT OR IGNORE INTO discovery_hits VALUES(?,?,?,?,?,?,?)',
                       (run,job,key,link,when.isoformat(),kind,extra[0] if extra else None))


def cycle_additions(db,run):
    """All new IDs including inbox and manual recoveries. Old runs lack a baseline."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='daily_baselines'").fetchone():
        return None
    bounds=db.execute("""SELECT last_id,(SELECT last_id FROM daily_baselines
                       WHERE run>? ORDER BY run LIMIT 1) FROM daily_baselines WHERE run=?""",
                      (run,run)).fetchone()
    if bounds is None:
        return None
    lower,upper=bounds
    return [r[0] for r in db.execute("""SELECT id FROM cases WHERE id>?
             AND (? IS NULL OR id<=?) ORDER BY id""",(lower,upper,upper))]


def ingest(db,run):
    if db.execute("SELECT 1 FROM discovery_search WHERE run=? AND state='pending'",(run,)).fetchone():
        raise ValueError("Finish all search jobs before ingest")

    todo = db.execute("""SELECT post,min(url),min(broadcast),count(distinct broadcast)
      FROM discovery_hits JOIN discovery_search USING(run,job)
      WHERE run=? AND kind='clip' GROUP BY post ORDER BY post""",(run,)).fetchall()
    for post,url,ch,n in todo:
        previous = db.execute('SELECT state FROM discovery_results WHERE run=? AND post=?',(run,post)).fetchone()
        if previous and previous[0] in ('added','known'):
            continue
        cid, state = None,'conflict'
        if n==1:
            try:
                print('Processing',ch,post,file=sys.stderr,flush=True)
                cid,state = review.ingest(db,ch,url)
            except (ValueError,OSError,EOFError,wave.Error,subprocess.TimeoutExpired) as exc:
                state = 'failed'
                reason = 'DNS resolution failed' if 'Failed to resolve' in str(exc) else type(exc).__name__
                print(post,reason,file=sys.stderr,flush=True)
        with db:
            db.execute('INSERT OR REPLACE INTO discovery_results VALUES(?,?,?,?)',(run,post,state,cid))


def coverage(db,run):
    summary = {}
    added=cycle_additions(db,run)
    for ch in CHANNELS:
        jobs = dict(db.execute('SELECT state,count(*) FROM discovery_search WHERE run=? AND channel=? GROUP BY state',(run,ch)))
        row = db.execute("""SELECT count(distinct post) posts,
          count(distinct CASE WHEN kind='clip' THEN post END) clips,
          count(distinct CASE WHEN kind='uncertain' THEN post END) uncertain,
          count(distinct CASE WHEN kind='clip' THEN cid END) linked_cases,
          count(distinct CASE WHEN kind='clip' AND r.state='added' THEN cid END) new_cases,
          count(distinct CASE WHEN kind='clip' AND r.state='known' THEN post END) duplicates,
          count(distinct CASE WHEN kind='clip' AND r.state IN ('failed','conflict') THEN post END) blocked
          FROM discovery_hits JOIN discovery_search USING(run,job)
          LEFT JOIN discovery_results r USING(run,post) WHERE run=? AND coalesce(broadcast,channel)=?""",(run,ch)).fetchone()
        if added is not None:
            # A case recovered via add --origin will be "known" on the next ingest.
            linked={tuple(r) for r in db.execute("""SELECT DISTINCT cid,post FROM discovery_results
                    JOIN discovery_hits USING(run,post) WHERE run=? AND broadcast=? AND kind='clip'
                    AND state IN ('added','known')""",(run,ch))}
            row=dict(row)
            row['new_cases']=len({cid for cid,post in linked}.intersection(added))
            row['duplicates']=len(linked)-row['new_cases']
        observed = row["posts"] or jobs.get("complete",0)+jobs.get("sampled",0)
        summary[ch] = dict(row if observed else {k:None for k in row.keys()}, searches=jobs,
                           complete=bool(jobs) and set(jobs)=={"complete"})
    return summary


def main():
    os.umask(0o077)
    p=argparse.ArgumentParser()
    p.add_argument('action',choices=['plan','record','ingest','show','probe'])
    p.add_argument('run',nargs='?',type=int)
    args=p.parse_args()
    db=review.connect()
    init(db)
    run=args.run
    if args.action=='plan':
        file=review.DATA/'discovery-sources.json'
        if not file.exists():
            file=review.ROOT/'config/sources.example.json'
        run=plan(db,datetime.now(timezone.utc).replace(microsecond=0),json.loads(file.read_text()))
    if not db.execute('SELECT 1 FROM discovery_runs WHERE id=?',(run,)).fetchone():
        p.error('Unknown run')
    if args.action=='record':
        record(db,run,observations(json.load(sys.stdin)))
    if args.action=='probe':
        data=json.load(sys.stdin)
        measure.probe(db,run,data['actor'],data['passed'])
    if args.action=='ingest':
        ingest(db,run)
        review.report(db)
    result=dict(run=run,ends=db.execute('SELECT ends FROM discovery_runs WHERE id=?',(run,)).fetchone()[0],
                coverage=coverage(db,run),depth=measure.summary(db,run))
    if args.action in ('plan','show'):
        result['jobs']=[dict(r) for r in db.execute('SELECT * FROM discovery_search WHERE run=?',(run,))]
    print(json.dumps(result,ensure_ascii=False))
    db.close()


if __name__=='__main__':
    main()
