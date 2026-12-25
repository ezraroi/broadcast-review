"""Public broadcast lookup. No access to case records or browser sessions."""
import argparse
import base64
import io
import json
import re
import subprocess
import sys
import tempfile
import unicodedata
import urllib.request
import wave
from urllib.parse import urlsplit, parse_qs


def extract(*args):
    cmd = ['yt-dlp','--ignore-config','--no-cache-dir','--no-playlist',
           '--socket-timeout','8','--retries','0','--skip-download','-J',*args]
    return json.loads(subprocess.run(cmd,check=True,capture_output=True,timeout=40).stdout)


def url(video):
    if not re.fullmatch(r'[A-Za-z0-9_-]{11}',video):
        raise ValueError('invalid_id')
    return 'https://www.youtube.com/watch?v='+video


def details(item):
    return dict(source=url(item['id']),title=item.get('title'),channel=item.get('channel'),
                uploaded=item.get('upload_date'),seconds=item.get('duration'))


def track(item):
    for origin in ('subtitles','automatic_captions'):
        for lang in ('iw-orig','he-orig','iw','he'):
            for entry in item.get(origin,{}).get(lang,[]):
                if entry['ext']!='json3':
                    continue
                link=urlsplit(entry['url'])
                if link.scheme!='https' or link.netloc not in ('www.youtube.com','youtube.com'):
                    continue
                if 'tlang' not in parse_qs(link.query):
                    return origin,lang,entry['url']
    raise ValueError('no_hebrew_track')


def normalize(value):
    return re.findall(r'\w+', ''.join(c for c in unicodedata.normalize('NFD',value.lower())
                                     if not unicodedata.combining(c)))


def matches(events,phrase,partial=False):
    terms=normalize(phrase)
    if not terms:
        raise ValueError('empty_phrase')
    words=[]
    for event in events:
        line=''.join(s.get('utf8','') for s in event.get('segs',[]))
        for word in normalize(line):
            words.append((word,event['tStartMs']/1000))
    if not words:
        raise ValueError('empty_track')
    hits=[]
    for i,(word,start) in enumerate(words):
        if partial:
            # A prefix can be attached to the first word in Hebrew captions.
            if not any(len(term)>=4 and word.endswith(term) and
                       word[:-len(term)] in ('','ה','ו','ב','ל','כ','מ','ש') for term in terms):
                continue
        elif word!=terms[0]:
            continue
        span=words[i:i+len(terms)]
        if partial or (span[-1][1]-start<=12 and [w for w,t in span]==terms):
            hits.append(dict(seconds=start,excerpt=' '.join(w for w,t in words[max(0,i-5):i+len(terms)+5])))
            if len(hits)==20:
                break
    return hits


def captions(video,phrase):
    item=extract(url(video))
    if item['id']!=video:
        raise ValueError('wrong_video')
    origin,lang,link=track(item)
    opener=urllib.request.build_opener(NoRedirect)
    with opener.open(link,timeout=10) as response:
        events=json.loads(response.read(8*1024*1024))['events']
    hits=matches(events,phrase)
    return dict(**details(item),origin=origin,language=lang,hits=hits,
                partial=[] if hits else matches(events,phrase,partial=True))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args):
        return None


def audio(video,start,length):
    if not 0<=start<86400 or not 1<=length<=10:
        raise ValueError('invalid_window')
    with tempfile.TemporaryDirectory() as tmp:
        media=tmp+'/speech.webm'
        cmd=['yt-dlp','--ignore-config','--no-cache-dir','--no-playlist','--socket-timeout','8',
             '--retries','0','--max-filesize','100M','-f','bestaudio[abr<100]/bestaudio',
             '-o',media,url(video)]
        subprocess.run(cmd,check=True,capture_output=True,timeout=90)
        cmd=['ffmpeg','-nostdin','-v','error','-protocol_whitelist','file',
             '-ss',str(start),'-i',media,'-t',str(length),
             '-ac','1','-ar','16000','-f','s16le','pipe:1']
        pcm=subprocess.run(cmd,check=True,capture_output=True,timeout=15).stdout
    if abs(len(pcm)-length*32000)>1600:
        raise ValueError('short_audio')
    buf=io.BytesIO()
    with wave.open(buf,'wb') as w:
        w.setparams((1,2,16000,0,'NONE','not compressed'))
        w.writeframes(pcm)
    return base64.b64encode(buf.getvalue()).decode()


def main():
    cli=argparse.ArgumentParser()
    subs=cli.add_subparsers(dest='action',required=True)
    subs.add_parser('search').add_argument('query')
    c=subs.add_parser('captions')
    c.add_argument('video')
    c.add_argument('phrase')
    a=subs.add_parser('audio')
    a.add_argument('video')
    a.add_argument('start',type=int)
    a.add_argument('length',type=int)
    args=cli.parse_args()
    try:
        if args.action=='audio':
            print(audio(args.video,args.start,args.length))
            return
        if args.action=='search':
            if not 1<=len(args.query.strip())<=150 or '\n' in args.query:
                raise ValueError('invalid_query')
            result=[details(i) for i in extract('--flat-playlist','ytsearch5:'+args.query)['entries'] if i]
        else:
            result=captions(args.video,args.phrase)
        print(json.dumps(result,ensure_ascii=False))
    except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError) as exc:
        reason=str(exc) if type(exc) is ValueError and re.fullmatch('[a-z_]+',str(exc)) else type(exc).__name__
        print(json.dumps(dict(state='unavailable',stage=args.action,reason=reason)))
        sys.exit(1)


if __name__=='__main__':
    main()
