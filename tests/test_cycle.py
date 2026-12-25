"""Daily integration with fictional observations and locked fixture answers only."""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import hashlib
import json
import unittest
import wave

import daily
import morning
import review
import screening


class CycleTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        data = patch.object(review, 'DATA', self.root)
        data.start()
        self.addCleanup(data.stop)
        self.db = review.connect()
        self.addCleanup(self.db.close)
        self.run = daily.begin(self.db, datetime(2026,12,25,6,tzinfo=timezone.utc))
        self.jobs = daily.advance(self.db,self.run)['pending']
        pcm = b'\x00\x10'*16000 + bytes(3200) + b'\x00\x10'*14400
        digest = hashlib.sha256(pcm).hexdigest()
        self.folder = self.root/digest
        self.folder.mkdir()
        with wave.open(str(self.folder/'audio.wav'),'wb') as audio:
            audio.setparams((1,2,16000,0,'NONE','not compressed'))
            audio.writeframes(pcm)
        (self.folder/'draft.srt').write_text('1\n00:00:00,600 --> 00:00:01,600\nבדיקה')
        with self.db:
            self.db.execute('INSERT INTO cases(channel,digest,seconds) VALUES(13,?,2)',(digest,))

    def test_inherited_stop(self):
        token,_=screening.prepare(self.db,1)
        role=next(iter(screening.QUESTIONS))
        key=screening.load(token)['roles'][role]['key']
        answer=dict(stop='inherited_context')
        (self.root/'screen'/(key+'.json')).write_text(json.dumps(answer))
        with self.assertRaisesRegex(ValueError,'Stopped'):
            screening.record(token,role,'worker')
        self.assertEqual(screening.load(token)['stop']['response'],answer)
        self.assertFalse(screening.load(token)['answers'])

    def publish(self):
        token,_ = screening.prepare(self.db,1)
        for role in screening.QUESTIONS:
            key=screening.load(token)['roles'][role]['key']
            (self.root/'screen'/(key+'.json')).write_text(json.dumps(
                dict(cue=1,priority='focus',finding='test',limit='unknown',question='what?')))
            screening.record(token,role,role)
        screening.publish(self.db,token)
        return json.loads(review.case(self.db,1)['review'])

    def test_snapshot_and_partial_coverage(self):
        first=review.report(self.db,snapshot_run=self.run)
        frozen=first.read_bytes()
        self.assertIn('ממתינים 5',first.read_text())
        self.assertNotIn('audio_scan',morning.briefing(self.db)['cases'][0])
        daily.advance(self.db,self.run,[[j['job'],'login' if j['channel']==12 else 'complete',[]]
                                       for j in self.jobs])
        second=review.report(self.db,snapshot_run=self.run)
        self.assertNotEqual(first,second)
        self.assertEqual(first.read_bytes(),frozen)
        self.assertEqual(second.stat().st_mode & 0o077,0)
        self.assertIn('כשלי גישה 5 · אין תצפיות זמינות',second.read_text())
        self.assertIn('פוסטים 0',second.read_text())
        with self.assertRaises(ValueError):
            review.report(self.db,snapshot_run=self.run+1)

    def test_scan_is_advisory(self):
        self.publish()
        result=morning.briefing(self.db)
        self.assertEqual(result['queues'],{'editorial_review':[1]})
        self.assertFalse(result['listening']['ids'])
        scan=result['cases'][0]['audio_scan']
        if scan.get('reason')=='numpy':
            self.skipTest('Optional numpy unavailable')
        self.assertEqual(scan['windows'],[[0,2]])
        self.assertEqual(scan['events'],[dict(kind='silence',start=1,end=1.1)])
        self.assertNotIn('continuity',result['cases'][0])
        self.assertIn('שקט דיגיטלי',review.report(self.db).read_text())
        (self.folder/'audio.wav').write_bytes(b'bad')
        self.assertEqual(morning.briefing(self.db)['listening']['scan_failures'],[1])
        self.assertIn('סריקת השמע לא הושלמה',review.report(self.db).read_text())

    def test_routing_after_editorial_check(self):
        r=self.publish()
        r['routine_reason']='no remaining basis'
        with self.assertRaises(ValueError):
            review.review(self.db,1,r)
        r.update(broadcaster=dict(speaker='guest',action='question',evidence='0:01',
                                  alternative='claim',reason='attributed'),
                 context=dict(state='sufficient',reason='complete'))
        review.review(self.db,1,r)
        self.assertEqual(morning.briefing(self.db)['queues'],{'routine':[1]})
        self.assertEqual(review.case(self.db,1)['color'],'orange')
        r.update(audio_request=dict(start=0,end=0.9,changes='word'),
                 continuity=dict(state='continuous',start=0.2,end=0.6,source='local',reason='checked'))
        with self.assertRaises(ValueError):
            review.review(self.db,1,r)
        del r['routine_reason']
        review.review(self.db,1,r)
        summary=morning.briefing(self.db)['listening']
        self.assertEqual(summary['ids'],[1])
        self.assertEqual(summary['playback_seconds'],0.9)
        self.assertIn('data-end="0.9"',review.report(self.db).read_text())
