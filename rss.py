"""Private RSS 2.0 pilot. Never fetch article links or write to the review queue."""
import argparse
import csv
import datetime as dt
from email.utils import parsedate_to_datetime
from http.client import HTTPException
import html
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent / 'data' / 'rss'
ZONE = ZoneInfo('Asia/Jerusalem')
LIMIT = 3_000_000
ESC = html.escape


class FeedRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Allow canonical trailing-slash redirects only on the configured endpoint.
        if req.full_url.rstrip('/') == newurl.rstrip('/'):
            return super().redirect_request(req, fp, code, msg, headers, newurl)
        return None


def check_url(url, feed=False):
    u = urlsplit(url)
    if (u.scheme not in (('https',) if feed else ('https', 'http')) or not u.hostname
            or u.username is not None or re.search(r'[\s\\\x00-\x1f]', url)):
        raise ValueError('invalid URL')
    return u.hostname


def parse(data):
    if len(data) > LIMIT or b'\0' in data or b'<!DOCTYPE' in data.upper():
        raise ValueError('unsafe or oversized XML')
    root = ET.fromstring(data)
    if root.tag != 'rss' or root.find('channel') is None:
        raise ValueError('expected RSS')
    items, rejected = {}, 0
    for node in root.findall('channel/item'):
        try:
            link = node.findtext('link', '').strip()
            check_url(link)
            stamp = parsedate_to_datetime(node.findtext('pubDate', ''))
            if not stamp.tzinfo:
                raise ValueError('missing timezone')
            guid = node.findtext('guid', '').strip() or link
            title = node.findtext('title', '')
            mentions = sorted(set(re.findall(r'(?:ערוץ|חדשות|רשת|קשת)\s*(1[234])\b', title)))
            row = (link, int(stamp.timestamp()), ', '.join(mentions))
            if guid in items and items[guid] != row:
                raise ValueError('conflicting GUID')
            items[guid] = row
        except (ValueError, TypeError, OverflowError):
            rejected += 1
    return items, rejected


def fetch(url, prior):
    headers = {'User-Agent': 'BroadcastReview/1.0 (personal RSS reader)'}
    if prior:
        for field, key in [('If-None-Match', 'etag'), ('If-Modified-Since', 'modified')]:
            if prior[key]:
                headers[field] = prior[key]
    try:
        with build_opener(FeedRedirect).open(Request(url, headers=headers), timeout=12) as response:
            return response.status, response.read(LIMIT + 1), response.headers
    except HTTPError as exc:
        exc.close()
        return exc.code, b'', {}


def init(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY, started INTEGER, morning INTEGER);
    CREATE TABLE IF NOT EXISTS polls(
        id INTEGER PRIMARY KEY, run INTEGER, name TEXT, url TEXT, host TEXT,
        status TEXT, rejected INTEGER, gap INTEGER, etag TEXT, modified TEXT,
        UNIQUE(run,url));
    CREATE TABLE IF NOT EXISTS hits(
        poll INTEGER, guid TEXT, link TEXT, published INTEGER, mentions TEXT,
        PRIMARY KEY(poll,guid));
    """)


def poll(db, run, name, url, download):
    host = check_url(url, feed=True)
    prior = db.execute("""SELECT * FROM polls WHERE url=? AND status IN ('ok','304','empty')
                          ORDER BY id DESC LIMIT 1""", (url,)).fetchone()
    old = {}
    if prior:
        old = {r[0]: tuple(r[1:]) for r in db.execute(
            'SELECT guid,link,published,mentions FROM hits WHERE poll=?', (prior['id'],))}
    items, rejected, etag, modified = {}, 0, None, None
    try:
        code, data, headers = download(url, prior)
        if code == 304 and prior and (prior['etag'] or prior['modified']):
            items, status = old, '304'
            etag, modified = prior['etag'], prior['modified']
        elif code == 200:
            items, rejected = parse(data)
            status = 'partial' if rejected else 'ok' if items else 'empty'
            etag, modified = headers.get('ETag'), headers.get('Last-Modified')
        else:
            status = 'HTTP ' + str(code)
    except (OSError, ValueError, ET.ParseError, LookupError, HTTPException) as exc:
        status = type(exc).__name__
    gap = bool(old and items and old.keys().isdisjoint(items))
    with db:
        pid = db.execute('INSERT INTO polls VALUES(NULL,?,?,?,?,?,?,?,?,?)',
                         (run, name, url, host, status, rejected, gap, etag, modified)).lastrowid
        db.executemany('INSERT INTO hits VALUES(?,?,?,?,?)',
                       ((pid, guid, *row) for guid, row in items.items()))
    return status


def collect(db, feeds, morning=False, download=fetch):
    if not isinstance(feeds, dict) or not feeds or len(set(feeds.values())) != len(feeds):
        raise ValueError('Expected distinct named feeds')
    for url in feeds.values():
        check_url(url, feed=True)
    with db:
        run = db.execute('INSERT INTO runs VALUES(NULL,?,?)',
                         (int(dt.datetime.now().timestamp()), morning)).lastrowid
    for name, url in feeds.items():
        poll(db, run, name, url, download)
    return run


def keys(db, start, end):
    return set(map(tuple, db.execute("""SELECT DISTINCT host,guid FROM polls
        JOIN hits ON hits.poll=polls.id WHERE run BETWEEN ? AND ?""", (start, end))))


def comparison(db):
    mornings = [r[0] for r in db.execute('SELECT id FROM runs WHERE morning ORDER BY id DESC LIMIT 2')]
    if len(mornings) < 2:
        return None
    end, start = mornings
    if end == start + 1:
        return None
    feeds = list(db.execute("""SELECT url,count(*),sum(status NOT IN ('ok','304') OR gap)
                               FROM polls WHERE run BETWEEN ? AND ? GROUP BY url""", (start, end)))
    usable = {url for url, n, bad in feeds if n == end-start+1 and not bad}
    if not usable:
        return None
    first, last, union = set(), set(), set()
    for url, run, host, guid in db.execute("""SELECT url,run,host,guid FROM polls
            JOIN hits ON poll=polls.id WHERE run BETWEEN ? AND ?""", (start, end)):
        if url not in usable:
            continue
        key = (host, guid)
        union.add(key)
        if run == start:
            first.add(key)
        if run == end:
            last.add(key)
    return dict(start=start, end=end, seen=len(union-first), missed=len(union-first-last),
                included=len(usable), excluded=len(feeds)-len(usable))


def local(ts):
    return dt.datetime.fromtimestamp(ts, ZONE).strftime('%d.%m.%Y %H:%M')


def event_metrics(db, folder):
    """Optional private annotations: link, local event key, channel, original found."""
    path = folder / 'events.csv'
    if not path.exists():
        return None
    publications, events = set(), {}
    with path.open(encoding='utf-8-sig', newline='') as f:
        for link, event, channel, found in csv.reader(f):
            matches = db.execute("""SELECT DISTINCT host,guid FROM polls JOIN hits
                ON poll=polls.id WHERE link=?""", (link,)).fetchall()
            if not matches or channel not in ('12','13','14') or not event.strip() or found not in ('0','1'):
                raise ValueError('Invalid events.csv row')
            publications.update(map(tuple, matches))
            key = (channel, event)
            events[key] = events.get(key, False) or found == '1'
    return dict(publications=len(publications), events=len(events), original=sum(events.values()),
                channels={c:sum(k[0] == c for k in events) for c in ('12','13','14')})


def freshness(db, run, started):
    stamps = db.execute("""SELECT min(published),max(published) FROM polls
        JOIN hits ON poll=polls.id WHERE run=? GROUP BY host,guid""", (run,))
    counts = dict(last24=0, last48=0, older=0, future=0, conflict=0)
    for low, high in stamps:
        age = started - high
        if low != high:
            counts['conflict'] += 1
        elif age < 0:
            counts['future'] += 1
        elif age >= 48*3600:
            counts['older'] += 1
        else:
            counts['last48'] += 1
            counts['last24'] += int(age < 24*3600)
    return counts


def report(db, folder):
    run, started = db.execute('SELECT id,started FROM runs ORDER BY id DESC LIMIT 1').fetchone()
    current = keys(db, run, run)
    prior = keys(db, 1, run-1)
    fresh = freshness(db, run, started)
    summary = dict(run=run, freshness=fresh, distinct=len(current), added=len(current-prior),
                   total=len(current|prior), comparison=comparison(db), sources={},
                   events=event_metrics(db, folder))
    page = ['''<!doctype html><html lang="he" dir="rtl"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta name="referrer" content="no-referrer"><title>ניסוי RSS</title>
    <style>body{font:17px/1.6 system-ui;color:#18333d;max-width:960px;margin:auto;padding:3vw}
    table{width:100%;border-collapse:collapse}th,td{text-align:right;padding:.4em;border-bottom:1px solid #dae4e5}
    h1,a{color:#00655d}summary{cursor:pointer}small{color:#466}a{overflow-wrap:anywhere}details{padding:.45em;border-bottom:1px solid #dae4e5}</style>
    <h1>איתור פרסומים · ניסוי RSS</h1>''',
    f'<b>דגימה {run} · {local(started)} · שעון ישראל</b>',
    f'<p>{len(current)} מזהי פרסום בדגימה · {len(current-prior)} נראו לראשונה · {len(current|prior)} במצטבר</p>',
    f'<p><b>פורסמו ב־24 שעות · {fresh["last24"]}　ב־48 שעות · {fresh["last48"]}</b>　'
    f'ישנים יותר · {fresh["older"]}　זמן עתידי או סותר · {fresh["future"]+fresh["conflict"]}</p>',
    '<p>לפי זמן הפרסום בפיד ביחס לדגימה. חלון 48 השעות כולל את 24 השעות האחרונות. מועד השידור דורש אימות.</p>',
    '<p>הספירה היא לפי אתר הפיד ומזהה הפרסום. אלה קישורים לבדיקה בלבד. ייתכנו כמה פרסומים לאותו אירוע.</p>',
    '<table><tr><th>פיד</th><th>מצב</th><th>פריטים</th><th>24 ש׳</th><th>48 ש׳</th><th>הישן ביותר</th><th>נפסלו בפענוח</th></tr>']
    for p in db.execute('SELECT * FROM polls WHERE run=? ORDER BY id', (run,)):
        n, oldest = db.execute('SELECT count(*),min(published) FROM hits WHERE poll=?',(p['id'],)).fetchone()
        recent = db.execute('''SELECT count(*) FILTER (WHERE ?-published BETWEEN 0 AND 86399),
            count(*) FILTER (WHERE ?-published BETWEEN 0 AND 172799) FROM hits WHERE poll=?''',
            (started, started, p['id'])).fetchone()
        state = p['status'] + (' · אין חפיפה' if p['gap'] else '')
        summary['sources'][p['name']] = state
        count = n if n or state in ('empty','304') else '—'
        page.append(f'<tr><td>{ESC(p["name"])}</td><td>{ESC(state)}</td><td>{count}</td>'
                    f'<td>{recent[0] if count != "—" else "—"}</td><td>{recent[1] if count != "—" else "—"}</td>'
                    f'<td>{local(oldest) if oldest is not None else "—"}</td><td>{p["rejected"]}</td></tr>')
    page.append('</table><p>304 מציין עותק שלא השתנה. כשל גישה משאיר את מספר הפריטים לא ידוע.</p>')
    metrics = summary['events']
    if metrics:
        page.append(f'<p>לפי סימון ידני במצטבר · {metrics["publications"]} פרסומים · '
                    f'{metrics["events"]} אירועים · {metrics["original"]} עם מקור שידור</p>')
    else:
        page.append('<p>טרם נמדדו מספר האירועים וזמינות ההקלטות.</p>')
    c = summary['comparison']
    page.append(f'<p>בין דגימות הבוקר {c["start"]} ו־{c["end"]} הופיעו {c["seen"]} מזהים שלא היו בראשונה. '
                f'{c["missed"]} מהם כבר לא הופיעו בשנייה. נכללו {c["included"]} פידים והוחרגו {c["excluded"]}.</p>' if c else
                '<p>אין עדיין שתי דגימות בוקר עם דגימות ביניים וכיסוי תקין להשוואה.</p>')
    page.append('<h2>קישורים מצטברים</h2><p>זמן הפרסום לפי הפיד. סימון ערוץ מבוסס על אזכור בכותרת בלבד.</p>')
    rows = db.execute("""SELECT host,guid,max(published) stamp,group_concat(DISTINCT name) sources,
        group_concat(DISTINCT nullif(mentions,'')) labels, min(run) first FROM polls
        JOIN hits ON hits.poll=polls.id GROUP BY host,guid ORDER BY stamp DESC,first DESC""")
    grouped = {}
    for host, guid, link in db.execute("SELECT DISTINCT host,guid,link FROM polls JOIN hits ON poll=polls.id"):
        grouped.setdefault((host, guid), []).append(link)
    for row in rows:
        links = grouped[row["host"], row["guid"]]
        page.append(f'<details><summary>{local(row["stamp"])} · {ESC(row["sources"])} · '
                    f'{ESC(row["labels"] or "ללא זיהוי")} <small>מדגימה {row["first"]}</small></summary>')
        for link in links:
            page.append(f'<p dir="ltr"><a rel="noreferrer" href="{ESC(link)}">{ESC(link)}</a></p>')
        page.append('</details>')
    path = folder / 'report.html'
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=folder, delete=False) as tmp:
        tmp.write('\n'.join(page) + '</html>')
    os.replace(tmp.name, path)
    summary['report'] = str(path)
    return summary


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['collect','report'])
    parser.add_argument('--morning', action='store_true', help='Mark this collection as a morning sample')
    args = parser.parse_args()
    path = ROOT / 'pilot.sqlite'
    if args.command == 'collect':
        feeds = json.loads((ROOT / 'feeds.json').read_text(encoding='utf-8'))
        db = sqlite3.connect(path)
        init(db)
    else:
        if args.morning:
            parser.error('--morning requires collect')
        db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)
    db.row_factory = sqlite3.Row
    with db:
        if args.command == 'collect':
            collect(db, feeds, args.morning)
        result = report(db, ROOT)
    db.close()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(any(s not in ('ok','304','empty') for s in result['sources'].values()))


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, OSError, sqlite3.Error) as error:
        sys.exit(str(error))
