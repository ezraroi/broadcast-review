import blind
import unittest
import tempfile
from unittest.mock import patch
from pathlib import Path
import wave
import review as r

class TestReview(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        data=patch.object(r,'DATA',self.root)
        data.start()
        self.addCleanup(data.stop)
        self.db=r.connect()
        self.addCleanup(self.db.close)
        self.audio=self.root/'source.wav'
        with wave.open(str(self.audio),'wb') as f:
            f.setparams((1,2,16000,0,'NONE','not compressed'))
            f.writeframes(bytes(32000))
        def stub(wav,prefix,model):
            path=prefix.with_suffix('.srt')
            path.write_text('00:00 --> 00:01\n<script>unsafe</script>')
            return path
        mock=patch.object(r,'transcribe',side_effect=stub)
        self.transcribe=mock.start()
        self.addCleanup(mock.stop)
        self.cid,_=r.ingest(self.db,12,str(self.audio),'https://x.com/example/status/123')
        self.green=dict(broadcaster=dict(speaker='guest',action='caption',evidence='00:01',alternative='quote',reason='framing',supported=True),
            context=dict(state='sufficient',reason='full sequence'),title='test',finding='test',color='green',verified=True,
            date='2026-01-01',counter='alternate',basis='rule',subject='x',body='text',program='test')

    def complete_run(self):
        token,paths=blind.prepare(self.db,self.cid)
        ans=dict(start=0,end=1,conclusion='test',evidence='sound',limit='unclear')
        for path in paths.values():
            self.assertEqual({f.name for f in Path(path).iterdir()},{'clip.wav','task.md'})
        blind.record(token,'observe',ans,'one')
        self.assertFalse((blind.location(token)/'audit.manifest').exists())
        with self.assertRaises(ValueError):
            blind.record(token,'assess',ans,'one')
        audit=blind.record(token,'assess',ans,'two')
        self.assertEqual(blind.read(audit/'opinions.json'),[ans,ans])
        with self.assertRaises(ValueError):
            r.review(self.db,self.cid,self.green|dict(blind_run=token))
        blind.record(token,'audit',ans,'three')
        self.green['blind_run']=token

    def test_first_message(self):
        token,paths=blind.prepare(self.db,self.cid)
        ans=dict(start=0,end=1,conclusion='test',evidence='sound',limit='unclear')
        for role,path in paths.items():
            message=blind.prompt(token,role)
            self.assertIn(path,message)
            self.assertNotIn('opinions.json',message)
            self.assertNotIn('x.com',message)
            self.assertNotIn(next(p for p in paths.values() if p!=path),message)
            self.assertIn('task.md, clip.wav',message)
            self.assertTrue((Path(path)/'task.md').read_text().startswith(blind.boundary(role)))
            self.assertTrue(message.startswith(blind.boundary(role)))
        blind.record(token,'observe',ans,'a')
        audit=blind.record(token,'assess',ans,'b')
        self.assertIn('opinions.json',blind.prompt(token,'audit'))
        self.assertTrue((audit/'task.md').read_text().startswith(blind.boundary('audit')))

    def test_stop_locks_run(self):
        for reason in ('exposed','unavailable','context','inherited_context','unexpected'):
            token,paths=blind.prepare(self.db,self.cid)
            with self.assertRaisesRegex(ValueError,'Stopped'):
                blind.record(token,'observe',dict(stop=reason),'one')
            with self.assertRaisesRegex(ValueError,'Stopped'):
                blind.prompt(token,'assess')
            stop=blind.read(blind.location(token)/'stopped.json')
            self.assertEqual(stop['response'],dict(stop=reason))
            if reason in ('context','inherited_context'):
                self.assertEqual(stop['reason'],'exposed')
            with self.assertRaisesRegex(ValueError,'Stopped'):
                blind.record(token,'assess',{},'two')
            self.assertFalse((blind.location(token)/'observe.answer').exists())

    def test_symlink_rejected(self):
        token,paths=blind.prepare(self.db,self.cid)
        clip=Path(paths['observe'])/'clip.wav'
        clip.unlink()
        clip.symlink_to(Path(paths['assess'])/'clip.wav')
        with self.assertRaisesRegex(ValueError,'Packet changed'):
            blind.prompt(token,'observe')

    def test_context_guards(self):
        with self.assertRaises(ValueError):
            r.review(self.db,self.cid,self.green)
        token,paths=blind.prepare(self.db,self.cid)
        ans=dict(start=0,end=1,conclusion='test',evidence='sound',limit='unclear')
        for change in [dict(end=2),dict(start=-1),dict(evidence=''),dict(limit='xx '*36),dict(extra=True)]:
            with self.assertRaises(ValueError):
                blind.record(token,'assess',ans|change,'two')
        (Path(paths['observe'])/'source.txt').write_text('leak')
        with self.assertRaises(ValueError):
            blind.record(token,'observe',ans,'one')
        self.complete_run()
        with self.assertRaises(ValueError):
            blind.completed(self.green['blind_run'],dict(id=20,digest='other'))

    def test_duplicates(self):
        for link in ['https://twitter.com/example/status/123?s=20','https://x.com/example/status/456']:
            self.assertEqual(r.ingest(self.db,12,str(self.audio),link),(self.cid,'known'))
        self.assertEqual(self.transcribe.call_count,1)
        self.assertEqual(self.db.execute('SELECT count(*) FROM sources').fetchone()[0],2)

    def test_scope_and_conflict(self):
        for channel in [11,14]:
            with self.assertRaises(ValueError):
                r.ingest(self.db,channel,str(self.audio))
        with self.assertRaises(ValueError):
            r.source('https://x.com.bad.test/example/status/123')

    def test_submission(self):
        self.complete_run()
        with self.assertRaises(ValueError):
            r.decide(self.db,self.cid,'approved','test')
        for change in [dict(verified=False),dict(missing='who'),dict(counter=''),dict(body='')]:
            with self.assertRaises(ValueError):
                r.review(self.db,self.cid,self.green|change)
        r.review(self.db,self.cid,self.green)
        r.decide(self.db,self.cid,'approved','test')
        r.review(self.db,self.cid,self.green|dict(body='changed'))
        with self.assertRaises(ValueError):
            r.decide(self.db,self.cid,'submitted','ref')
        for state in ['approved','submitted','answered']:
            r.decide(self.db,self.cid,state,'reference')
        with self.assertRaises(ValueError):
            r.review(self.db,self.cid,self.green)

    def test_broadcaster_gate(self):
        self.complete_run()
        for update in (dict(broadcaster=None),dict(context=None),
                       dict(broadcaster=dict(self.green['broadcaster'],supported=False)),
                       dict(context=dict(state='needed',reason='cut'))):
            with self.assertRaises(ValueError):
                r.review(self.db,self.cid,self.green|update)

    def test_continuity_evidence(self):
        from screening import check_continuity
        evidence=dict(state='continuous',start=2,end=3,source='local',reason='checked word')
        review=dict(color='orange',audio_request=dict(start=1,end=4))
        for field, value in [('source',' '),('reason',''),('state',[]),('state','available'),
                             ('start',False),('start',0),('end',5),('end',2),('end',float('nan'))]:
            with self.subTest(field=field,value=value), self.assertRaises(ValueError):
                check_continuity(dict(review,continuity={**evidence,field:value}), 6)
        check_continuity(dict(review,continuity=evidence), 6)

    def test_screen(self):
        import screening as sc
        row=r.case(self.db,self.cid)
        draft=self.root/row['digest']/'draft.srt'
        draft.write_text('1\n00:00:00,000 --> 00:00:00,980\nערוץ 14 @person https://x.com/private')
        token,info=sc.prepare(self.db,self.cid)
        for role in sc.QUESTIONS:
            p=sc.load(token)['roles'][role]
            task=self.root/'screen'/(p['key']+'.md')
            for value in ('ערוץ 14','@person','https://x.com'):
                self.assertNotIn(value,task.read_text())
            a=dict(cue=1,priority='focus' if role=='observe' else 'routine',
                   finding='<script>test</script>',limit='limit',question='question')
            task.with_suffix('.json').write_text(r.json.dumps(a))
            if role=='assess':
                with self.assertRaises(ValueError):
                    sc.record(token,role,'observe')
                with self.assertRaises(ValueError):
                    sc.publish(self.db,token)
            sc.record(token,role,role)
        sc.publish(self.db,token)
        self.assertIn('disputed',r.case(self.db,self.cid)['review'])
        self.assertNotIn('<script>test',r.report(self.db).read_text())
        with self.assertRaises(ValueError):
            sc.publish(self.db,token)
        import morning
        item=morning.briefing(self.db)['cases'][0]
        self.assertFalse(item['needs_audio'])
        self.assertTrue(item['audio_required_for_green'])
        self.assertIsNone(item['question'])
        orange=r.json.loads(r.case(self.db,self.cid)['review'])
        orange['audio_request']=dict(start=0,end=1,changes='speaker')
        with self.assertRaises(ValueError):
            r.review(self.db,self.cid,orange)
        orange.update(broadcaster=self.green['broadcaster'],context=self.green['context'])
        with self.assertRaisesRegex(ValueError,'continuity'):
            r.review(self.db,self.cid,orange)
        ev=dict(state='unknown',start=0.4,end=0.6,source='<test>',reason='only image is continuous')
        orange['continuity']=ev
        for state in ('unknown','gap'):
            ev['state']=state
            with self.assertRaisesRegex(ValueError,'continuous decisive'):
                r.review(self.db,self.cid,orange)
            pending=orange.copy()
            del pending['audio_request']
            r.review(self.db,self.cid,pending)
            item=morning.briefing(self.db)['cases'][0]
            self.assertEqual(item['next'],'continuity')
            self.assertFalse(item['needs_audio'])
            self.assertEqual(item['continuity'],ev)
            self.assertIn('&lt;test&gt;',r.report(self.db).read_text())
        ev.update(state='continuous',reason='direct check in interval')
        r.review(self.db,self.cid,orange)
        self.assertTrue(morning.briefing(self.db)['cases'][0]['needs_audio'])
        self.assertIn('לתחילת הבדיקה',r.report(self.db).read_text())
        orange['audio_request']['end']=2
        with self.assertRaises(ValueError):
            r.review(self.db,self.cid,orange)
        orange['audio_request']['end']=1
        orange['context']=dict(state='needed',reason='cut',question='continuation?',locator='studio',
                               changes='response',start=0,end=1)
        with self.assertRaises(ValueError):
            r.review(self.db,self.cid,orange)
        orange['audio_request']['independent_reason']='separate statement'
        r.review(self.db,self.cid,orange)
        item=morning.briefing(self.db)['cases'][0]
        self.assertEqual(item['next'],'context')
        self.assertTrue(item['needs_audio'])
        self.assertEqual(item['context_question'],'continuation?')
        green=dict(self.green,screen_run=token)
        green['context']=dict(green['context'],resolution='complete')
        with self.assertRaises(ValueError):
            r.review(self.db,self.cid,green)
        green['human_audio']=dict(confirmed=True,start=0,end=1,heard='test')
        with self.assertRaisesRegex(ValueError,'continuity'):
            r.review(self.db,self.cid,green)
        green['continuity']=ev
        green['human_audio']['end']=0.5
        with self.assertRaisesRegex(ValueError,'continuous decisive'):
            r.review(self.db,self.cid,green)
        checked=dict(orange,human_audio=dict(green['human_audio'],heard='<heard>'))
        del checked['audio_request']
        r.review(self.db,self.cid,checked)
        self.assertFalse(morning.briefing(self.db)['cases'][0]['human_audio_confirmed'])
        checked['human_audio']['end']=1
        r.review(self.db,self.cid,checked)
        self.assertTrue(morning.briefing(self.db)['cases'][0]['human_audio_confirmed'])
        page=r.report(self.db).read_text()
        self.assertIn('אימות שמע אנושי',page)
        self.assertIn('&lt;heard&gt;',page)
        self.assertNotIn('השמע טרם אומת',page)
        green['human_audio']['end']=1
        r.review(self.db,self.cid,green)
        self.assertEqual(r.case(self.db,self.cid)['color'],'green')

    def test_secondary_coverage(self):
        self.complete_run()
        r.review(self.db,self.cid,dict(title='test',color='orange',finding='test',missing='origin',subject_channel=14))
        self.assertIn('שידור המקור הנבדק · ערוץ 14',r.report(self.db).read_text())
        self.assertEqual(r.case(self.db,self.cid)['channel'],12)
        with self.assertRaises(ValueError):
            r.review(self.db,self.cid,self.green)
        with self.assertRaises(ValueError):
            r.review(self.db,self.cid,dict(self.green,subject_channel=14))

    def test_report(self):
        self.complete_run()
        out=r.report(self.db).read_text()
        self.assertIn('דורש שיפוט אנושי',out)
        self.assertIn('ממתינים לבדיקה ראשונה · 1',out)
        self.assertIn('<strong>0</strong>דורש שיפוט אנושי',out)
        self.assertIn('טרם ניתנה המלצה',out)
        self.assertNotIn('<script>',out)
        self.assertNotIn('טיוטה להגשה ידנית',out)
        r.review(self.db,self.cid,self.green)
        self.assertIn('טיוטה להגשה ידנית',r.report(self.db).read_text())
        r.review(self.db,self.cid,dict(color='white',title='demo',finding='reason'))
        self.assertEqual(r.case(self.db,self.cid)['color'],'white')

    def test_failure_recovery(self):
        import sys
        url='https://x.com/test/status/777'
        with patch.object(sys,'argv',['review.py','add','14',url]),patch.object(r,'execute',side_effect=ValueError('offline')):
            self.assertEqual(r.main(),1)
        self.assertIn('offline',r.report(self.db).read_text())
        self.assertEqual(self.db.execute('SELECT count(*) FROM cases').fetchone()[0],1)

    def test_diagnostics_are_not_transcript(self):
        import sys
        r.execute([sys.executable,'-c','import os; os.write(2,bytes([255]))'])
        with self.assertRaisesRegex(ValueError,'failed'):
            r.execute([sys.executable,'-c','import sys; sys.exit(1)'])

    def test_remote_retry_and_same_post(self):
        import shutil
        url='https://x.com/test/status/234'
        calls=[]
        def execute(args):
            if args[0]=='yt-dlp':
                calls.append((args[-1],args[args.index('-f')+1]))
                shutil.copy(self.audio,args[args.index('-o')+1].replace('%(ext)s','wav'))
            else:
                shutil.copy(self.audio,args[-1])
        transcript=self.root/'retry.srt'
        transcript.write_text('1\n00:00:00,000 --> 00:00:01,000\ntest\n')
        with patch.object(r,'execute',side_effect=execute),patch.object(r,'transcribe',side_effect=[ValueError('bad srt'),transcript]) as transcribe:
            with wave.open(str(self.audio),'wb') as f:
                f.setparams((1,2,16000,0,'NONE','not compressed'))
                f.writeframes(b'ab'*16000)
            cid,state=r.ingest(self.db,12,url)
            self.assertEqual(state,'added')
            self.assertEqual(transcribe.call_count,2)
            self.assertEqual(r.ingest(self.db,12,url),(cid,'known'))
            self.assertEqual(calls,[(url,'bestaudio/best'),(url,'best.2')])

    def test_submitted_report_has_no_submission_link(self):
        self.complete_run()
        r.review(self.db,self.cid,self.green)
        r.decide(self.db,self.cid,'approved','test')
        r.decide(self.db,self.cid,'submitted','test')
        page=r.report(self.db).read_text()
        self.assertIn('הנוסח שאושר לפני ההגשה',page)
        self.assertNotIn('טופס הנציבות',page)

    def test_complaint_number_is_not_an_answer(self):
        import morning
        with self.assertRaises(ValueError):
            r.record_reference(self.db,self.cid,'00123')
        self.complete_run()
        r.review(self.db,self.cid,self.green)
        for state in ('approved','submitted'):
            r.decide(self.db,self.cid,state,'test')
        for _ in range(2):
            r.record_reference(self.db,self.cid,'00123')
        for invalid in ('','123','abc'):
            with self.assertRaises(ValueError):
                r.record_reference(self.db,self.cid,invalid)
        item=morning.briefing(self.db,self.cid)['cases'][0]
        self.assertEqual((item['state'],item['next'],item['complaint_number']),
                         ('submitted','follow_up','00123'))
        self.assertEqual(sum(x['action']=='reference' for x in item['history']),1)
        self.assertIn('מספר פנייה <bdi>00123</bdi>',r.report(self.db).read_text())
        r.decide(self.db,self.cid,'answered','test')
        self.assertEqual(r.case(self.db,self.cid)['complaint_number'],'00123')
