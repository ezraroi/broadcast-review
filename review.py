#!/usr/bin/env python3
"""Local, single-operator review queue. No submission or publishing integration."""
import argparse
import datetime as dt
import hashlib
import html
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import wave
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
DATA = ROOT / 'data'
LABELS = {'green': 'מוכנה להגשה', 'orange': 'דורש שיפוט אנושי', 'white': 'נפסל'}
STATES = {'pending':'ממתין להחלטה','approved':'אושר ידנית','declined':'הוחלט לא להגיש',
          'submitted':'דווח שהוגש','answered':'התקבלה תשובה'}
FIELDS = ('title','program','date','finding','counter','missing','basis','subject','body')
LINK = re.compile(r'https://(?:www\.|mobile\.)?(?:x|twitter)\.com/([A-Za-z0-9_]{1,15}|i/web)/status/([0-9]{1,22})(?:/video/[0-9]+)?/?(?:[?#].*)?')

def now():
    return dt.datetime.now(ZoneInfo('Asia/Jerusalem')).isoformat(timespec='seconds')

def connect():
    DATA.mkdir(exist_ok=True, mode=0o700)
    db = sqlite3.connect(DATA / 'cases.sqlite',timeout=10)
    db.row_factory = sqlite3.Row
    db.executescript("""
    PRAGMA foreign_keys=ON;
    CREATE TABLE IF NOT EXISTS cases(
      id INTEGER PRIMARY KEY, channel INTEGER CHECK(channel IN (12,13,14)),
      digest TEXT UNIQUE, seconds REAL, engine TEXT, created TEXT,
      color TEXT DEFAULT 'orange', review TEXT DEFAULT '{}', state TEXT DEFAULT 'pending');
    CREATE TABLE IF NOT EXISTS archived_cases(
      case_id INTEGER PRIMARY KEY REFERENCES cases, batch TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS sources(
      key TEXT PRIMARY KEY, url TEXT, case_id INTEGER REFERENCES cases);
    CREATE TABLE IF NOT EXISTS history(
      case_id INTEGER REFERENCES cases, at TEXT, action TEXT, note TEXT);
    CREATE TABLE IF NOT EXISTS attempts(
      source TEXT PRIMARY KEY, channel INTEGER, at TEXT, error TEXT);
    """)
    if 'complaint_number' not in {col['name'] for col in db.execute('PRAGMA table_info(cases)')}:
        db.execute('ALTER TABLE cases ADD COLUMN complaint_number TEXT')
    return db

def source(url):
    m = LINK.fullmatch(url)
    if not m:
        raise ValueError('Expected a public X post URL')
    return m[2], 'https://x.com/'+m[1]+'/status/'+m[2]

def execute(args):
    r = subprocess.run(args, capture_output=True, timeout=900)
    if r.returncode:
        raise ValueError(str(args[0])+' '+(r.stderr.decode('utf-8', errors='replace').strip() or 'failed')[-380:])

def transcribe(wav, prefix, model):
    execute(['whisper-cli','-ng','-m',model,'-l','he','-f',wav,'-osrt','-of',prefix])
    out = Path(str(prefix)+'.srt')
    if '-->' not in out.read_text():
        raise ValueError('No speech recognized')
    return out

def prepare_audio(location,tmp,url,selector):
    if selector:
        execute(['yt-dlp','--ignore-config','--no-playlist','--no-progress','--retries','1',
                 '--socket-timeout','15','-f',selector,'-o',str(tmp/'clip.%(ext)s'),url])
        media, = list(tmp.glob('clip.*'))
    else:
        media = Path(location).expanduser().resolve()
    if not media.is_file():
        raise ValueError('Missing media file')
    wav = tmp/'audio.wav'
    execute(['ffmpeg','-nostdin','-v','error','-protocol_whitelist','file,pipe','-i',media,
             '-map','0:a:0','-t','601','-ac','1','-ar','16000','-c:a','pcm_s16le',wav])
    with wave.open(str(wav)) as f:
        seconds = f.getnframes()/f.getframerate()
        if not 0 < seconds <= 600:
            raise ValueError('Choose a clip up to 10 minutes')
        digest = hashlib.sha256(f.readframes(f.getnframes())).hexdigest()
    return wav,digest,seconds

def ingest(db,channel,location,origin='',model=None):
    if channel not in (12,13,14):
        raise ValueError('Channel must be 12, 13 or 14')
    remote = '://' in location
    url = ''
    if remote or origin:
        key,url = source(location if remote else origin)
        old = db.execute('SELECT c.* FROM sources s JOIN cases c ON c.id=s.case_id WHERE s.key=?',(key,)).fetchone()
        if old:
            if old['channel'] != channel:
                raise ValueError('Post already assigned to another channel')
            return old['id'],'known'
    model = model or DATA/'ggml-small.bin'
    with tempfile.TemporaryDirectory(dir=DATA) as name:
        tmp = Path(name)
        # Keep downloads and transcripts from the two renditions isolated.
        formats = ('bestaudio/best','best.2') if remote else (None,)
        for index,selector in enumerate(formats):
            attempt=tmp/str(index)
            attempt.mkdir()
            try:
                wav,digest,seconds=prepare_audio(location,attempt,url,selector)
            except (ValueError, wave.Error, EOFError, subprocess.TimeoutExpired):
                if index+1==len(formats):
                    raise
                print('Retrying alternate media format',file=sys.stderr)
                continue
            if not url:
                key = 'audio:'+digest
            old = db.execute('SELECT id,channel FROM cases WHERE digest=?',(digest,)).fetchone()
            if old and old['channel'] != channel:
                raise ValueError('Identical audio on another channel. Check broadcast attribution.')
            if not old:
                try:
                    srt = transcribe(wav,attempt/'draft',model)
                except (ValueError, subprocess.TimeoutExpired):
                    if index+1==len(formats):
                        raise
                    print('Retrying transcription with alternate media format',file=sys.stderr)
                    continue
            break
        with db:
            if old:
                cid = old['id']
            else:
                cid = db.execute('INSERT INTO cases(channel,digest,seconds,engine,created) VALUES(?,?,?,?,?)',
                                 (channel,digest,seconds,model.name,now())).lastrowid
                folder = DATA/digest
                folder.mkdir(exist_ok=True)
                wav.replace(folder/'audio.wav')
                srt.replace(folder/'draft.srt')
                db.execute('INSERT INTO history VALUES(?,?,?,?)',(cid,now(),'ingest',model.name))
            db.execute('INSERT OR IGNORE INTO sources VALUES(?,?,?)',(key,url,cid))
            if url:
                db.execute('DELETE FROM attempts WHERE source=?',(url,))
        return cid,'known' if old else 'added'

def case(db,cid):
    row = db.execute('SELECT * FROM cases WHERE id=?',(cid,)).fetchone()
    if not row:
        raise ValueError('Unknown ID')
    return row

def review(db,cid,r):
    row = case(db,cid)
    if row['state'] in ('submitted','answered'):
        raise ValueError('Submitted record is frozen')
    if not isinstance(r,dict) or r.get('color') not in LABELS:
        raise ValueError('Invalid color')
    if any(not isinstance(r.get(k,''),str) for k in FIELDS):
        raise ValueError('Text fields expected')
    required = ['title','finding']
    if r['color']=='orange':
        required += ['missing']
    target = r.get('subject_channel',row['channel'])
    if type(target) is not int or target not in (12,13,14):
        raise ValueError('Invalid subject channel')
    import context_check
    prior = json.loads(row['review'])
    context_check.validate(r,row,prior)
    if 'routine_reason' in r:
        if ('screen_run' not in r or r['color']!='orange' or not r.get('broadcaster')
                or not context_check.text(r['routine_reason']) or 'audio_request' in r
                or r.get('context',{}).get('state') not in ('sufficient','found')
                or (r['context']['state']=='found' and not r['context'].get('resolution'))
                or not isinstance(r.get('continuity',{}),dict)
                or r.get('continuity',{}).get('state') in ('gap','unknown')):
            raise ValueError('Resolve material questions before marking routine')
    if 'audio_request' in r:
        req=r['audio_request']
        ctx=r.get('context')
        if ('screen_run' not in r or r['color']!='orange' or row['state']!='pending'
                or not ctx or not r.get('broadcaster') or not isinstance(req,dict)):
            raise ValueError('Listening request requires pending screening and editorial checks')
        resolved=ctx['state']=='sufficient' or (ctx['state']=='found' and ctx.get('resolution'))
        if not resolved and not context_check.text(req.get('independent_reason')):
            raise ValueError('Explain why listening is independent of missing context')
        if (not context_check.text(req.get('changes')) or not context_check.text(r.get('missing'))
                or any(type(req.get(k)) not in (float,int) for k in ('start','end'))
                or not 0<=req['start']<req['end']<=row['seconds']):
            raise ValueError('Specify a listening question, interval and effect on the assessment')
    if r['color']=='green':
        if target!=row['channel'] or json.loads(row['review']).get('subject_channel',row['channel'])!=row['channel']:
            raise ValueError('Link the original broadcast separately before recommending a complaint')
        required += ['program','date','counter','basis','subject','body']
        if r.get('verified') is not True or r.get('missing','').strip():
            raise ValueError('Verify audio and resolve material doubts first')
    if any(not r.get(k,'').strip() for k in required):
        raise ValueError('Required: '+', '.join(required))
    if r.get('date') and dt.date.fromisoformat(r['date'])>dt.date.fromisoformat(now()[:10]):
        raise ValueError('Future broadcast date')
    if 'screen_run' in r:
        import screening
        screening.completed(r['screen_run'],row)
        if 'blind_run' in r or r['color']=='white':
            raise ValueError('Keep screening separate from final review')
        if r['color']=='green':
            screening.check_audio(r['screen_run'],row,r)
        screening.check_continuity(r,row['seconds'])
    elif r['color']=='green' or 'blind_run' in r:
        import blind
        blind.completed(r.get('blind_run'), row)
    payload = json.dumps(r,ensure_ascii=False,sort_keys=True)
    with db:
        db.execute("UPDATE cases SET review=?,color=?,state='pending' WHERE id=?",(payload,r['color'],cid))
        db.execute('INSERT INTO history VALUES(?,?,?,?)',(cid,now(),'review',payload))

def decide(db,cid,action,note):
    row = case(db,cid)
    allowed = {'pending':['declined','approved'],'approved':['submitted','declined'],
               'submitted':['answered']}
    if action not in allowed.get(row['state'],[]) or (action=='approved' and row['color']!='green'):
        raise ValueError('Invalid transition. Only green drafts can be approved.')
    if not note.strip():
        raise ValueError('Supply a reason or reference')
    with db:
        db.execute('UPDATE cases SET state=? WHERE id=?',(action,cid))
        db.execute('INSERT INTO history VALUES(?,?,?,?)',(cid,now(),action,note))

def record_reference(db,cid,number):
    if not re.fullmatch(r'[0-9]+',number):
        raise ValueError('Expected a numeric complaint number')
    with db:
        updated=db.execute("""UPDATE cases SET complaint_number=?
            WHERE id=? AND state IN ('submitted','answered') AND complaint_number IS NULL""",
            (number,cid))
        if not updated.rowcount:
            row=case(db,cid)
            if row['complaint_number']==number:
                return
            if row['complaint_number'] is not None:
                raise ValueError('Case already has a different complaint number')
            raise ValueError('Record submission before adding a complaint number')
        db.execute('INSERT INTO history VALUES(?,?,?,?)',(cid,now(),'reference',number))


PRIORITY={'focus':'האזנה ממוקדת','disputed':'קריאות שונות','unclear':'התמלול לא ברור','routine':'ללא מוקד בולט'}

STAGES = {'routine':'ללא מוקד פעיל','continuity':'בירור רציפות השמע','screen':'ממתין לבדיקה ראשונה','editorial_review':'בדיקת אחריות המשדר',
          'context':'איתור הקשר','blocked':'חסר מקור להמשך','reassess':'בדיקת תיעוד נוסף',
          'human':LABELS['orange'],'ready':LABELS['green'],'closed':LABELS['white'],
          'follow_up':'מעקב'}

def next_step(row,info):
    if row['state']!='pending':
        return 'follow_up'
    if not info:
        return 'screen'
    if row['color']!='orange':
        return 'ready' if row['color']=='green' else 'closed'
    ctx=info.get('context',{})
    if ctx.get('state') in ('needed','unavailable'):
        return 'context' if ctx['state']=='needed' else 'blocked'
    if ctx.get('state')=='found' and not ctx.get('resolution','').strip():
        return 'reassess'
    if 'screen_run' in info and info.get('continuity',{}).get('state') in ('unknown','gap'):
        return 'continuity'
    if 'screen_run' in info and not info.get('broadcaster'):
        return 'editorial_review'
    if 'screen_run' in info and info.get('routine_reason'):
        return 'routine'
    return 'human'


def audio_scan(row,info,answers):
    try:
        import audio_signals
    except ImportError:
        return dict(state='unavailable',reason='numpy')
    try:
        return audio_signals.inspect(DATA/row['digest']/'audio.wav',row,answers,info)
    except (OSError, ValueError, EOFError, wave.Error):
        return dict(state='unavailable',reason='audio_or_timing')


def latest_discovery(db):
    tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if 'discovery_runs' not in tables:
        return None
    if 'daily_runs' in tables:
        last=db.execute('SELECT id,ends,day FROM discovery_runs JOIN daily_runs ON id=run ORDER BY day DESC LIMIT 1').fetchone()
    else:
        last=db.execute('SELECT id,ends,NULL FROM discovery_runs ORDER BY id DESC LIMIT 1').fetchone()
    if not last:
        return None
    from discovery.collect import coverage,cycle_additions
    from discovery import measure
    return dict(run=last[0],ends=last[1],day=last[2],coverage=coverage(db,last[0]),
                depth=measure.summary(db,last[0]),added_this_cycle=cycle_additions(db,last[0]))


def report(db, snapshot_run=None):
    esc = html.escape
    discovery=latest_discovery(db)
    if snapshot_run is not None and (not discovery or not discovery['day'] or discovery['run']!=snapshot_run):
        raise ValueError('Use the latest daily run for a new snapshot')
    rows = db.execute("SELECT * FROM cases ORDER BY CASE color WHEN 'green' THEN 1 WHEN 'orange' THEN 2 ELSE 3 END,id DESC").fetchall()
    archived={r[0] for r in db.execute('SELECT case_id FROM archived_cases')}
    rows=[r for r in rows if r['id'] not in archived]
    stages={r['id']:next_step(r,json.loads(r['review'])) for r in rows}
    def rank(row):
        r=json.loads(row['review'])
        if row['color']=='green':
            return 0
        if row['color']=='white':
            return 7
        return dict(focus=1,disputed=2,unclear=4,routine=6).get(r.get('priority'),3 if r else 5)
    rows.sort(key=lambda r: ({'ready':0,'human':1,'follow_up':3}.get(stages[r['id']],2),rank(r)))
    failures = db.execute('SELECT * FROM attempts ORDER BY at DESC').fetchall()
    page = [(ROOT/'template.html').read_text(),f'<header>סקירה מקומית　/　{now()[:16].replace("T"," ")}　·　שעון ישראל</header>',
            '<h1>בדיקת שידורים</h1><p>ערוצים 12, 13 ו־14　·　כל הקטעים שנקלטו　·　הגשה ידנית בלבד</p><nav>']
    unreviewed = sum(not json.loads(r['review']) for r in rows)
    for color,label in LABELS.items():
        count = list(stages.values()).count({'green':'ready','orange':'human','white':'closed'}[color])
        page.append(f'<div class="{color}"><strong>{count}</strong>{label}</div>')
    page.append('</nav>')
    if snapshot_run is not None:
        page.append(f'<p>עותק בוקר · {esc(discovery["day"])} · '
                    '<a href="report.html">למצב העדכני של התיקים</a></p>')
    if discovery:
        page.append(f'<h2>כיסוי האיתור · ריצה {discovery["run"]}</h2>'
                    f'<small>סוף חלון החיפוש <bdi>{esc(discovery["ends"])}</bdi></small>')
        added=discovery['added_this_cycle']
        if added is not None:
            links=' · '.join(f'<a href="#case-{cid}">{cid}</a>' for cid in added)
            page.append(f'<p>תיקים שנוספו מתחילת המחזור כולל התיבה ושחזור · {len(added)}　{links}</p>')
        for channel, stats in discovery['coverage'].items():
            jobs=stats['searches']
            page.append(f'<p>ערוץ {channel} · חיפושים מלאים {jobs.get("complete",0)} · '
                        f'מדגמיים {jobs.get("sampled",0)} · ממתינים {jobs.get("pending",0)} · '
                        f'כשלי גישה {jobs.get("failed",0)+jobs.get("login",0)} · '
                        + ('אין תצפיות זמינות' if stats['posts'] is None else
                           f'פוסטים {stats["posts"]} · תיקים חדשים {stats["new_cases"]} · חסומים {stats["blocked"]}')
                        + '</p>')
        from discovery import measure
        page.append(measure.render(discovery['depth']))
    else:
        page.append('<p>אין ריצת איתור מתועדת.</p>')
    requests=[(row['id'],json.loads(row['review']).get('audio_request')) for row in rows
              if row['state']=='pending' and row['color']=='orange']
    requests=[(cid,req) for cid,req in requests if req]
    if requests:
        duration=sum(req['end']-req['start'] for _,req in requests)
        links=' · '.join(f'<a href="#case-{cid}">תיק {cid}</a>' for cid,_ in requests)
        page.append(f'<h2>בקשות האזנה · {len(requests)}</h2><p>{links}</p>'
                    f'<p>{duration:.1f} שניות בהשמעה אחת, לפני חזרות וזמן החלטה.</p>')
    for stage in ('routine','editorial_review','continuity','context','blocked','reassess','follow_up'):
        ids=[cid for cid,v in stages.items() if v==stage]
        if ids:
            links=' · '.join(f'<a href="#case-{i}">{i}</a>' for i in ids)
            page.append(f'<p>{STAGES[stage]} ({len(ids)})　{links}</p>')
    if unreviewed:
        seconds = round(sum(r['seconds'] for r in rows if not json.loads(r['review'])))
        page.append(f'<article class="orange"><b>ממתינים לבדיקה ראשונה · {unreviewed}</b><p>משך שמע כולל {seconds//60} דקות ו־{seconds%60} שניות. הקטעים בתור אינם נספרים בהמלצות שלמעלה. התמלולים טרם אומתו.</p></article>')
    if failures:
        page.append(f'<aside><b>הקליטה חלקית · {len(failures)} תקלות פתוחות</b>')
        for f in failures:
            page.append(f'<details><summary>{f["channel"]} · {esc(f["source"])}</summary><pre dir="ltr">{esc(f["error"])}</pre></details>')
        page.append('</aside>')
    if archived and (DATA/'pilot.html').is_file():
        page.append(f'<p><a href="pilot.html">ארכיון הפיילוט · {len(archived)} תיקים</a></p>')
    if not rows:
        page.append('<p>אין קטעים בתור השוטף.</p>')
    for row in rows:
        cid,c,d = row['id'],row['color'],row['digest']
        r = json.loads(row['review'])
        status = STAGES[stages[cid]]
        decision = STATES[row["state"]] if stages[cid] in ('human','ready','follow_up') else ('טרם ניתנה המלצה' if not r else 'אין צורך בהחלטה כעת')
        page.append(f'<article id="case-{cid}" class="{c}"><section><b>{status}</b>　·　{decision}　·　מזהה {cid}</section>')
        if row['complaint_number']:
            page.append(f'<p>מספר פנייה <bdi>{esc(row["complaint_number"])}</bdi></p>')
        if r.get('subject_channel',row['channel']) != row['channel']:
            page.append(f'<b>שידור המקור הנבדק · ערוץ {int(r["subject_channel"])}　|　הקטע נאסף מתוך דיון בערוץ {row["channel"]}</b>')
        page.append(f'<h2>תיעוד מערוץ {row["channel"]}　·　{esc(r.get("title","ממתין לבדיקה ראשונה"))}</h2>')
        page.append(f'<small>{esc(r.get("program",""))}　·　מועד שידור {esc(r.get("date") or "לא אומת")}　·　{row["seconds"]:.1f} שניות</small>')
        for url, in db.execute("SELECT url FROM sources WHERE case_id=? AND url<>''",(cid,)):
            page.append(f'　<a href="{esc(url)}" target="_blank" rel="noreferrer">לצפייה במקור ↗</a>')
        page.append(f'<audio controls preload="none" src="{d}/audio.wav"></audio>')
        if r.get('screen_run'):
            import screening
            answers=screening.completed(r['screen_run'],row)
            if r.get('routine_reason'):
                page.append(f'<p>{esc(r["routine_reason"])}</p>')
            if c=='orange' and row['state']=='pending' and stages[cid]!='routine':
                scan=audio_scan(row,r,answers)
                if scan['state']=='unavailable':
                    page.append('<aside>סריקת השמע לא הושלמה. בדוק את הכלים, הקובץ והזמנים.</aside>')
                else:
                    labels={'silence':'שקט דיגיטלי','low':'ירידת עוצמה','jump':'שינוי חד'}
                    page.append(f'<details><summary>בדיקת שמע למרכז · {len(scan["events"])} סימונים</summary>'
                                '<p>הסימונים אינם הוכחת חיתוך. היעדר סימון אינו אישור רציפות.</p>')
                    for ev in scan['events']:
                        page.append(f'<button type="button" data-seek="{max(0,ev["start"]-2)}">'
                                    f'{labels[ev["kind"]]} · {ev["start"]:.3f} שניות</button> ')
                    page.append('</details>')
            if r.get('continuity'):
                ev=r['continuity']
                page.append(f'<p>רציפות שמע · <bdi>{ev["start"]}–{ev["end"]}</bdi> שניות · '
                            f'{screening.CONTINUITY[ev["state"]]} · {esc(ev["source"])}</p>'
                            f'<p>{esc(ev["reason"])}</p>')
            confirmation=screening.confirmed_window(row,r)
            if confirmation:
                page.append(f'<h3>אימות שמע אנושי · <bdi>{confirmation["start"]}–{confirmation["end"]}</bdi> שניות</h3>'
                            f'<p>{esc(confirmation["heard"])}</p>')
            elif c=='orange':
                if 'audio_request' in r and row['state']=='pending':
                    req=r['audio_request']
                    page.append(f'<h3>האזנה ממוקדת · <bdi>{req["start"]}–{req["end"]}</bdi> שניות</h3>'
                                f'<button type="button" data-seek="{req["start"]}" data-end="{req["end"]}">לתחילת הבדיקה</button>'
                                f'<p>{esc(r["missing"])}</p><p>{esc(req["changes"])}</p>')
                else:
                    page.append('<h3>סינון תמלול · השמע טרם אומת</h3>')
            page.append('<p>הזמנים לפי תמלול אוטומטי. לחיצה מתחילה מעט לפני השורה המסומנת.</p>')
            for role,label in [('audit','ביקורת'),('observe','תיאור'),('assess','הערכה')]:
                times=answers[role]['times']
                start=times.split(',')[0]
                h,m,s=map(int,start.split(':'))
                pos=max(0,h*3600+m*60+s-5)
                page.append(f'<button type="button" data-seek="{pos}">{label} · <bdi>{start}</bdi></button> ')
            page.append('<details><summary>שלוש הקריאות לפי התמלול</summary>')
            for role,label in [('observe','תיאור'),('assess','הערכה'),('audit','ביקורת')]:
                a=answers[role]['answer']
                page.append(f'<h3>{label} · {PRIORITY[a["priority"]]}</h3><p>{esc(a["finding"])}</p><p>{esc(a["limit"])}</p><p>{esc(a["question"])}</p>')
            page.append('</details>')
        for key,label in [('finding','מה מצאנו'),('counter','פרשנות חלופית'),('missing','מה חסר להכרעה'),('basis','הבסיס לבדיקה')]:
            if key=='missing' and r.get('screen_run') and (r.get('audio_request') or stages[row['id']]=='editorial_review'):
                continue
            if r.get(key):
                page.append(f'<h3>{label}</h3><p>{esc(r[key])}</p>')
        if r.get('broadcaster'):
            page.append('<h3>אחריות המשדר</h3>')
            for key,label in [('speaker','דברי הדובר'),('action','פעולת המערכת'),('evidence','ראיה'),('alternative','חלופה'),('reason','מסקנה')]:
                page.append(f'<p><b>{label}</b> · {esc(r["broadcaster"][key])}</p>')
        if r.get('context'):
            ctx=r['context']
            label={'needed':'נדרשת השלמה','unavailable':'לא אותר','found':'נמצא תיעוד','sufficient':'ההקשר מספיק'}[ctx['state']]
            page.append(f'<h3>הקשר · {label}</h3>')
            for key in ('question','reason','changes','attempt','source','time','observation','resolution'):
                if ctx.get(key):
                    page.append(f'<p>{esc(str(ctx[key]))}</p>')
        if r.get('blind_run'):
            import blind
            page.append('<details><summary>תשובות הבודקים · שמע בלבד · הציטוטים כפופים להכרעה למעלה</summary>')
            for role,record in zip(('תיאור','הערכה','ביקורת'),blind.completed(r['blind_run'],row)):
                a=record['answer']
                page.append(f'<h3>{role} · <bdi>{a["start"]}–{a["end"]}</bdi> שניות</h3><p>{esc(a["conclusion"])}</p><p>{esc(a["evidence"])}</p><small>{esc(a["limit"])}</small>')
            page.append('</details>')
        if c=='green':
            sent=row['state'] in ('submitted','answered')
            label='הנוסח שאושר לפני ההגשה' if sent else 'טיוטה להגשה ידנית'
            page.append(f'<details><summary>{label}</summary><p>טלוויזיה · ערוץ {row["channel"]}</p><h3>הנדון</h3><p>{esc(r["subject"])}</p><h3>תוכן הפנייה</h3><p>{esc(r["body"])}</p>')
            if not sent:
                page.append('<a href="https://www.rashut2.org.il/טופס-פנייה">טופס הנציבות ↗</a>')
            page.append('</details>')
        draft=(DATA/d/'draft.srt').read_text()
        page.append(f'<details><summary>תמלול מכונה לא מאומת · {esc(row["engine"] or "לא תועד")}</summary><pre>{esc(draft)}</pre></details>')
        page.append('<details><summary>היסטוריית טיפול</summary>')
        for at,act,note in db.execute('SELECT at,action,note FROM history WHERE case_id=? ORDER BY rowid',(cid,)):
            if act=='reference':
                act='נרשם מספר פנייה'
            if act=='review':
                note=json.loads(note)['finding']
            page.append(f'<p>{at[:16]} · {esc(STATES.get(act,act))} · {esc(note)}</p>')
        page.append('</details></article>')
    page.append('</main></html>')
    if snapshot_run is not None:
        prefix=f'morning-{discovery["day"]}-run-{snapshot_run}-'
        with tempfile.NamedTemporaryFile(mode='w',dir=DATA,prefix=prefix,suffix='.html',delete=False) as out:
            out.write('\n'.join(page))
        return Path(out.name)
    target=DATA/'report.html'
    temp=target.with_suffix('.tmp')
    temp.write_text('\n'.join(page))
    temp.replace(target)
    return target

def main():
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    cmds=p.add_subparsers(dest='cmd',required=True)
    a=cmds.add_parser('add')
    a.add_argument('channel',type=int,choices=(12,13,14))
    a.add_argument('media')
    a.add_argument('--origin',default='')
    b=cmds.add_parser('batch')
    b.add_argument('file',type=Path)
    for parser in (a,b):
        parser.add_argument('--model',type=Path)
    r=cmds.add_parser('review')
    r.add_argument('id',type=int)
    r.add_argument('file',type=Path)
    t=cmds.add_parser('decision')
    t.add_argument('id',type=int)
    t.add_argument('action',choices=['approved','declined','submitted','answered'])
    t.add_argument('note')
    ref=cmds.add_parser('reference')
    ref.add_argument('id',type=int)
    ref.add_argument('number')
    cmds.add_parser('report')
    args=p.parse_args()
    db=connect()
    errors=0
    if args.cmd in ('add','batch'):
        jobs=[]
        if args.cmd=='batch':
            for n,line in enumerate(args.file.read_text().splitlines(),1):
                if not line.strip() or line.lstrip().startswith('#'):
                    continue
                ch,url=line.split()
                if ch not in ('12','13','14'):
                    raise ValueError(f'Invalid channel on line {n}')
                jobs.append((int(ch),source(url)[1],''))
        else:
            jobs.append((args.channel,args.media,args.origin))
        for ch,loc,origin in jobs:
            key=source(loc)[1] if '://' in loc else str(Path(loc).expanduser().resolve())
            try:
                print(ch,ingest(db,ch,loc,origin,args.model),flush=True)
                with db:
                    db.execute('DELETE FROM attempts WHERE source=?',(key,))
            except (OSError,ValueError,EOFError,subprocess.TimeoutExpired,wave.Error) as ex:
                errors+=1
                print(ch,key,str(ex),file=sys.stderr)
                with db:
                    db.execute('INSERT OR REPLACE INTO attempts VALUES(?,?,?,?)',(key,ch,now(),str(ex)))
    elif args.cmd=='review':
        review(db,args.id,json.loads(args.file.read_text()))
    elif args.cmd=='decision':
        decide(db,args.id,args.action,args.note)
    elif args.cmd=='reference':
        record_reference(db,args.id,args.number)
    print(report(db))
    db.close()
    return int(errors>0)

if __name__=='__main__':
    try:
        sys.exit(main())
    except (OSError,ValueError,sqlite3.Error) as error:
        sys.exit(str(error))
