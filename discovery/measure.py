"""One checkpoint per distinct X query, without post text or credentials."""
from collections import Counter
import json
import review

ACTORS = ('operator','collector')
STEPS = ('browser','login','latest','result','time','verified','reload')
OK = ('empty','end','limit')
ERRORS = ('login','browser','timeout','error','rate_limit')


def init(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS discovery_attempts(
      id INTEGER PRIMARY KEY, run INTEGER, job TEXT, actor TEXT, reason TEXT,
      loaded INTEGER, outside INTEGER, missing INTEGER, stamps TEXT,
      created TEXT DEFAULT CURRENT_TIMESTAMP,
      FOREIGN KEY(run,job) REFERENCES discovery_search);
    CREATE TABLE IF NOT EXISTS discovery_probes(
      id INTEGER PRIMARY KEY, run INTEGER REFERENCES discovery_runs, actor TEXT,
      passed INTEGER, created TEXT DEFAULT CURRENT_TIMESTAMP);
    """)


def probe(db,run,actor,steps):
    if actor not in ACTORS or steps!=list(STEPS[:len(steps)]):
        raise ValueError('Supply the ordered list of passed browser checks')
    with db:
        db.execute('INSERT INTO discovery_probes(run,actor,passed) VALUES(?,?,?)',(run,actor,len(steps)))


def validate(item):
    if not isinstance(item,dict) or set(item)!={'job','actor','stop','loaded','outside','missing','hits'}:
        raise ValueError('Expected one measured query')
    actor,reason,hits=item['actor'],item['stop'],item['hits']
    if actor not in ACTORS or reason not in OK+ERRORS+('timestamp','stalled') or not isinstance(hits,list):
        raise ValueError('Invalid actor, reason or hits')
    loaded,outside,missing=item['loaded'],item['outside'],item['missing']
    if any(type(n)!=int or n<0 for n in (outside,missing)):
        raise ValueError('Invalid counts')
    checked=len(hits)+outside+missing
    if loaded is None:
        if checked or reason not in ERRORS:
            raise ValueError('Unknown depth requires a failed search')
        state='login' if reason=='login' else 'failed'
    elif type(loaded)!=int or loaded<checked or len(hits)>10:
        raise ValueError('Invalid search depth')
    elif reason in ('empty','end'):
        if missing or checked!=loaded or (reason=='empty')!=(loaded==0):
            raise ValueError('Incomplete search')
        state='complete'
    elif reason=='limit':
        if len(hits)!=10 or missing:
            raise ValueError('Sample limit not met')
        state='sampled'
    elif reason in ('browser','login') or checked==0 or (reason=='timestamp' and not missing):
        raise ValueError('Document missing times or use null for inaccessible results')
    else:
        state='sampled'
    stamps={}
    clean=[]
    for hit in hits:
        if not isinstance(hit,list) or len(hit) not in (4,5):
            raise ValueError('Missing timestamp evidence')
        post,_=review.source(hit[0])
        if post in stamps or hit[-1] not in ('result','post','verified'):
            raise ValueError('Duplicate post or unknown timestamp origin')
        if hit[2]=='clip' and hit[-1] not in ('post','verified'):
            raise ValueError('Open the clip post to confirm its time')
        stamps[post]=hit[-1]
        clean.append(hit[:-1])
    return state,clean,stamps


def summary(db,run):
    ready=db.execute("SELECT 1 FROM sqlite_master WHERE name='discovery_attempts'").fetchone()
    probes={}
    attempts={}
    if ready:
        for actor,n in db.execute('SELECT actor,passed FROM discovery_probes WHERE run=? ORDER BY id',(run,)):
            probes[actor]='ok' if n==len(STEPS) else STEPS[n]
        for a in db.execute("""SELECT a.*,s.query FROM discovery_attempts a
              JOIN discovery_search s USING(run,job) WHERE run=? ORDER BY a.id""",(run,)):
            stamps=json.loads(a['stamps'])
            attempts.setdefault(a['query'],[]).append(dict(
                actor=a['actor'],stop=a['reason'],loaded=a['loaded'],outside=a['outside'],
                missing=a['missing'],checked=None if a['loaded'] is None else
                len(stamps)+a['outside']+a['missing'],in_window=len(stamps) if a['loaded'] is not None else None,
                times=dict(Counter(stamps.values()))))
    queries={}
    for job,q,state in db.execute('SELECT job,query,state FROM discovery_search WHERE run=? ORDER BY job',(run,)):
        entry=queries.setdefault(q,dict(jobs=[],attempts=attempts.get(q,[]),states=[]))
        entry['jobs'].append(job)
        entry['states'].append(state)
    rows=list(queries.values())
    latest=[r['attempts'][-1] for r in rows if r['attempts']]
    route=next((a for a in ('collector','operator') if probes.get(a)=='ok'),None)
    return dict(probes=probes,recommended_actor=route,unique_queries=len(rows),measured=len(latest),
                gaps=sum(a['stop'] not in OK for a in latest),
                retries=sum(max(0,len(r['attempts'])-1) for r in rows),queries=rows)


def render(depth):
    from html import escape
    names={'operator':'מרכז','collector':'סוכן'}
    reasons={'end':'סוף התוצאות','empty':'אין תוצאות','limit':'מכסת הדגימה',
             'browser':'אין דפדפן','login':'נדרשת הזדהות','error':'תקלה',
             'timestamp':'חסר זמן','stalled':'הטעינה נעצרה','timeout':'תם הזמן',
             'rate_limit':'הגבלת גישה'}
    lines=[f'<details><summary>עומק החיפוש · נמדדו {depth["measured"]} מתוך '
           f'{depth["unique_queries"]} שאילתות ייחודיות · פערים מתועדים {depth["gaps"]} · '
           f'ניסיונות חוזרים {depth["retries"]}</summary>']
    for actor in ACTORS:
        status=depth['probes'].get(actor)
        result='לא נבדק' if not status else ('עבר' if status=='ok' else 'נעצר בשלב '+escape(status))
        lines.append(f'<p>{names[actor]} · {result}</p>')
    lines.append('<p>הספירה מתייחסת לתוצאות שנטענו בפועל. סך התוצאות באתר אינו ידוע.</p>')
    for row in depth['queries']:
        jobs=escape(', '.join(row['jobs']))
        if not row['attempts']:
            lines.append(f'<p><bdi>{jobs}</bdi> · אין מדידת עומק</p>')
        for a in row['attempts']:
            t=a['times']
            counts=('אין ספירה' if a['loaded'] is None else
                    f'נטענו {a["loaded"]} · נבדקו {a["checked"]} · בחלון {a["in_window"]} · '
                    f'מחוץ לחלון {a["outside"]} · חסר זמן {a["missing"]} · '
                    f'זמן מהחיפוש בלבד {t.get("result",0)} · מהפוסט בלבד {t.get("post",0)} · '
                    f'הוצלבו {t.get("verified",0)}')
            lines.append(f'<p><bdi>{jobs}</bdi> · {names[a["actor"]]} · {counts} · {reasons[a["stop"]]}</p>')
    return ''.join(lines)+'</details>'
