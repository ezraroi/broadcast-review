"""Evidence-only context requests, separate from the reviewer's assessment."""
import argparse
import hashlib
import json
import os
from urllib.parse import urlsplit

import review


def text(value):
    return isinstance(value, str) and 0 < len(value.strip()) <= 700


def validate(r, row, prior):
    green = r['color'] == 'green'
    account = r.get('broadcaster')
    if green or account is not None:
        if not isinstance(account, dict) or not all(text(account.get(k)) for k in
                ('speaker', 'action', 'evidence', 'alternative', 'reason')):
            raise ValueError('Separate speaker, editorial action, evidence, alternative and reason')
        if green and account.get('supported') is not True:
            raise ValueError('Broadcaster responsibility unresolved')
    ctx = r.get('context')
    prev = prior.get('context', {})
    if not ctx and prev and prev.get('state') in ('needed','unavailable'):
        raise ValueError('Resolve or carry forward the open context request')
    if ctx is None:
        if green:
            raise ValueError('Explain context sufficiency')
        return
    if not isinstance(ctx, dict) or not text(ctx.get('reason')):
        raise ValueError('Context rationale required')
    if 'resolution' in ctx and not text(ctx['resolution']):
        raise ValueError('Invalid context resolution')
    state = ctx.get('state')
    if state not in ('needed','unavailable','found','sufficient'):
        raise ValueError('Invalid context state')
    if state in ('needed','unavailable'):
        if r['color']!='orange' or not all(text(ctx.get(k)) for k in ('question','locator')):
            raise ValueError('Missing context must remain orange with a neutral question and locator')
        if not text(ctx.get('changes')):
            raise ValueError('Describe how the answer could change the assessment')
        if state=='unavailable' and not text(ctx.get('attempt')):
            raise ValueError('Record sources checked')
    if green and state=='found' and not text(ctx.get('resolution')):
        raise ValueError('Reassess retrieved evidence first')
    if state=='found':
        if not all(text(ctx.get(k)) for k in ('source','time','observation')):
            raise ValueError('Context source, time and observation required')
        url=urlsplit(ctx['source'])
        if url.scheme!='https' or not url.hostname or url.username or url.password:
            raise ValueError('Use public HTTPS source')
    if prev.get('state') in ('needed','unavailable') and state=='sufficient':
        if not text(ctx.get('resolution')):
            raise ValueError('Explain why the previous gap no longer matters')
    if state!='sufficient':
        start,end=ctx.get('start'),ctx.get('end')
        if any(type(v) not in (float,int) for v in (start,end)) or not 0<=start<end<=row['seconds']:
            raise ValueError('Provide a valid interval in the clip')


def request(db,cid):
    row=review.case(db,cid)
    r=json.loads(row['review'])
    ctx=r.get('context',{})
    if row['state']!='pending' or ctx.get('state') not in ('needed','unavailable'):
        raise ValueError('No open context request')
    return dict(token=hashlib.sha256(row['review'].encode()).hexdigest(),
                channel=r.get('subject_channel',row['channel']),
                **{k:ctx[k] for k in ('question','locator','start','end')})


def resolve(db,cid,answer):
    req=request(db,cid)
    if answer.get('token')!=req['token'] or answer.get('state') not in ('found','unavailable'):
        raise ValueError('Stale or invalid answer')
    r=json.loads(review.case(db,cid)['review'])
    ctx=r['context']
    keys=('source','time','observation') if answer['state']=='found' else ('attempt',)
    ctx.update({k:answer.get(k) for k in keys})
    ctx.pop('resolution',None)
    ctx['state']=answer['state']
    if ctx['state']=='found':
        r['missing']='מה משתנה בהערכה בעקבות התיעוד הנוסף?'
    review.review(db,cid,r)


if __name__=='__main__':
    os.umask(0o077)
    cli=argparse.ArgumentParser()
    cli.add_argument('action',choices=['request','resolve'])
    cli.add_argument('cid',type=int)
    cli.add_argument('file',nargs='?')
    args=cli.parse_args()
    db=review.connect()
    if args.action=='request':
        print(json.dumps(request(db,args.cid),ensure_ascii=False))
    else:
        if not args.file:
            cli.error('Answer file required')
        with open(args.file) as f:
            resolve(db,args.cid,json.load(f))
        print(review.report(db))
