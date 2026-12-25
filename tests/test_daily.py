from datetime import datetime,timezone,timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json
import unittest
import context_check
import daily
import review
import morning


class DailyTest(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        data=patch.object(review,'DATA',Path(tmp.name))
        data.start()
        self.addCleanup(data.stop)
        self.db=review.connect()
        self.addCleanup(self.db.close)
        self.now=datetime(2026,12,1,21,45,tzinfo=timezone.utc)
        self.db.execute("INSERT INTO cases(channel,digest,seconds) VALUES(12,'original',15)")
        self.db.commit()

    def test_resume_and_midnight(self):
        r=daily.begin(self.db,self.now)
        self.assertEqual(daily.begin(self.db,self.now+timedelta(minutes=5)),r)
        start=daily.advance(self.db,r)
        self.assertEqual(len(start['pending']),15)
        first=start['pending'][0]['job']
        records=[[first,'sampled',[['https://x.com/a/status/111','2026-12-01T18:10:00Z','clip',12]]]]
        jobs=daily.advance(self.db,r,records)['pending']
        self.assertEqual(len(jobs),14)
        with patch.object(review,'ingest',return_value=(1,'known')) as add:
            result=daily.advance(self.db,r,[[j['job'],'complete',[]] for j in jobs])
            self.assertEqual(result['collection'],'collected')
            daily.advance(self.db,r)
            add.assert_called_once()
        self.assertNotEqual(daily.begin(self.db,self.now+timedelta(minutes=20)),r)

    def test_missing_access(self):
        r=daily.begin(self.db,self.now)
        jobs=daily.advance(self.db,r)['pending']
        summary=daily.advance(self.db,r,[[j['job'],'login',[]] for j in jobs])
        self.assertEqual(summary['collection'],'partial')
        self.assertEqual(summary['search_failures'],15)
        self.assertIsNone(summary['coverage'][12]['posts'])

    def test_context(self):
        c=dict(state='needed',reason='cut',changes='possible correction',
               question='What follows?',start=1,end=10,locator='show name')
        r=dict(title='private',finding='secret',color='orange',missing='gap',context=c)
        review.review(self.db,1,r)
        req=context_check.request(self.db,1)
        self.assertNotIn('secret',str(req))
        message=context_check.prompt(self.db,1)
        self.assertIn('source_lookup.py',message)
        self.assertIn(req['token'],message)
        for private in ('secret','possible correction','private','gap'):
            self.assertNotIn(private,message)
        self.assertEqual(morning.briefing(self.db)['queues'],{'context':[1]})
        with self.assertRaises(ValueError):
            review.review(self.db,1,dict(r,context=None))
        with self.assertRaises(ValueError):
            context_check.resolve(self.db,1,dict(token=req['token'],state='found',source='javascript:bad',time='1',observation='text'))
        with patch.object(review,'report'):
            context_check.resolve(self.db,1,dict(token=req['token'],state='unavailable',attempt='archive'))
            self.assertEqual(morning.briefing(self.db)['queues'],{'blocked':[1]})
            with self.assertRaises(ValueError):
                context_check.resolve(self.db,1,dict(token=req['token'],state='unavailable',attempt='archive'))
            context_check.resolve(self.db,1,dict(token=context_check.request(self.db,1)['token'],state='found',
                                  source='https://example.com/video',time='01:00',observation='response'))
        self.assertEqual(morning.briefing(self.db)['queues'],{'reassess':[1]})
        self.assertEqual(review.case(self.db,1)['color'],'orange')

    def test_archive(self):
        self.db.execute("INSERT INTO archived_cases VALUES(1,'pilot')")
        self.assertEqual(morning.briefing(self.db)['cases'],[])
        self.assertTrue(morning.briefing(self.db,1)['cases'][0]['archived'])
        self.assertEqual(review.case(self.db,1)['state'],'pending')

    def test_cycle_counts_recovery_once_across_restarts(self):
        run=daily.begin(self.db,self.now)
        jobs=daily.advance(self.db,run)['pending']
        stamp='2026-12-01T18:10:00Z'
        hits=[[f'https://x.com/a/status/{n}',stamp,'clip',12] for n in (111,112)]
        records=[[j['job'],'complete',hits if i==0 else []] for i,j in enumerate(jobs)]
        with patch.object(review,'ingest',side_effect=ValueError('offline')):
            self.assertEqual(daily.advance(self.db,run,records)['collection'],'partial')
        with self.db:
            self.db.execute("INSERT INTO cases(channel,digest,seconds) VALUES(12,'recovered',15)")
            self.db.execute("INSERT INTO cases(channel,digest,seconds) VALUES(14,'manual',5)")
        self.assertEqual(run,daily.begin(self.db,self.now))
        with patch.object(review,'ingest',return_value=(2,'known')):
            result=daily.advance(self.db,run)
        self.assertEqual(result['coverage'][12]['new_cases'],1)
        self.assertEqual(result['coverage'][12]['duplicates'],1)
        self.assertEqual(review.latest_discovery(self.db)['added_this_cycle'],[2,3])
        next_run=daily.begin(self.db,self.now+timedelta(days=1))
        self.db.execute("INSERT INTO cases(channel,digest,seconds) VALUES(14,'later',5)")
        self.assertEqual(daily.collect.cycle_additions(self.db,run),[2,3])
        self.assertEqual(daily.collect.cycle_additions(self.db,next_run),[4])
