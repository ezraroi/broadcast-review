import tempfile
import unittest
from pathlib import Path
from datetime import datetime,timezone,timedelta
from unittest.mock import patch
import review
from discovery.collect import plan,init,coverage,record,ingest

class Discovery(unittest.TestCase):
    def setUp(self):
        root=tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        patcher=patch.object(review,'DATA',Path(root.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.db=review.connect()
        self.addCleanup(self.db.close)
        init(self.db)
        self.end=datetime.now(timezone.utc)
        self.run_id=plan(self.db,self.end,{str(c):[] for c in (12,13,14)})
        self.hit=['https://x.com/account/status/123?extra=abc',(self.end-timedelta(hours=48)).isoformat(),'clip',12]

    def finish(self):
        jobs=self.db.execute("SELECT job FROM discovery_search WHERE state='pending'").fetchall()
        record(self.db,self.run_id,[(j[0],'failed',[]) for j in jobs])

    def test_gap(self):
        self.finish()
        for row in coverage(self.db,self.run_id).values():
            self.assertEqual(row['searches'],{'failed':5})
            self.assertIsNone(row['posts'])

    def test_bounds_and_atomicity(self):
        for invalid in [['https://invalid.local',*self.hit[1:]],
                        [self.hit[0],self.end.isoformat(),'clip',12],
                        [*self.hit[:2],'comment']]:
            with self.assertRaises(ValueError):
                record(self.db,1,[('12-0','sampled',[self.hit,invalid])])
            self.assertFalse(self.db.execute('SELECT * FROM discovery_hits').fetchall())

    def test_conflict(self):
        record(self.db,1,[(j,'sampled',[[*self.hit[:3],int(j[:2])]]) for j in ('12-0','13-0')])
        self.finish()
        with patch.object(review,'ingest') as mock:
            ingest(self.db,1)
            mock.assert_not_called()
        self.assertEqual(coverage(self.db,1)[12]['blocked'],1)

    def test_cross_channel(self):
        with self.assertRaises(ValueError):
            record(self.db,1,[('14-0','sampled',[self.hit[:3]])])
        record(self.db,1,[('14-0','sampled',[self.hit])])
        self.finish()
        with patch.object(review,'ingest',side_effect=ValueError('offline')) as mock:
            ingest(self.db,1)
            mock.assert_called_once_with(self.db,12,'https://x.com/account/status/123')
        self.assertEqual(coverage(self.db,1)[12]['clips'],1)
        self.assertEqual(coverage(self.db,1)[14]['clips'],0)

    def test_retry(self):
        record(self.db,1,[('12-0','sampled',[self.hit,self.hit]),
                          ('12-1','complete',[self.hit,['https://x.com/a/status/321',self.hit[1],'uncertain']])])
        with self.assertRaises(ValueError):
            ingest(self.db,1)
        self.finish()
        with patch.object(review,'ingest',side_effect=ValueError('offline')) as mock:
            ingest(self.db,1)
            mock.assert_called_once_with(self.db,12,'https://x.com/account/status/123')
        self.db.execute('INSERT INTO cases(id,channel) VALUES(7,12)')
        with patch.object(review,'ingest',return_value=(7,'known')) as mock:
            ingest(self.db,1)
            ingest(self.db,1)
            self.assertEqual(mock.call_count,1)
        row=coverage(self.db,1)[12]
        self.assertEqual((row['duplicates'],row['uncertain'],row['new_cases']),(1,1,0))

    def test_probe_retry_shared_query(self):
        from discovery import measure
        run=plan(self.db,self.end,{'12':['shared'],'13':['shared'],'14':[]})
        measure.probe(self.db,run,'collector',[])
        measure.probe(self.db,run,'operator',list(measure.STEPS))
        first=dict(job='12-5',actor='collector',stop='browser',loaded=None,outside=0,missing=0,hits=[])
        record(self.db,run,[first])
        depth=measure.summary(self.db,run)
        self.assertEqual(depth['probes'],dict(collector='browser',operator='ok'))
        self.assertEqual(depth['gaps'],1)
        self.assertEqual(depth['unique_queries'],16)
        self.assertIsNone(coverage(self.db,run)[12]['posts'])
        second=dict(first,actor='operator',stop='end',loaded=2,outside=1,hits=[self.hit+['verified']])
        record(self.db,run,[second])
        with self.assertRaises(ValueError):
            record(self.db,run,[second])
        depth=measure.summary(self.db,run)
        self.assertEqual((depth['gaps'],depth['retries'],depth['measured']),(0,1,1))
        row=next(q for q in depth['queries'] if len(q['jobs'])==2)
        self.assertEqual(row['states'],['complete','complete'])
        self.assertEqual(row['attempts'][1]['times'],{'verified':1})
        self.assertEqual(row['attempts'][1]['checked'],2)
        self.assertIn('הוצלבו 1',measure.render(depth))
        self.assertEqual(coverage(self.db,run)[12]['clips'],1)

    def test_depth_guards(self):
        from discovery import measure
        item=dict(job='12-0',actor='operator',stop='end',loaded=1,outside=0,missing=0,
                  hits=[self.hit+['post']])
        for changes in [dict(stop='limit'),dict(loaded=2),dict(missing=1,loaded=2),
                        dict(loaded=True),dict(stop='empty'),dict(hits=[self.hit+['result']]),
                        dict(hits=[self.hit+['age']]),dict(loaded=2,hits=item['hits']*2),
                        dict(hits=[[self.hit[0],self.end.isoformat(),'other','result']])]:
            with self.assertRaises(ValueError):
                record(self.db,1,[dict(item,**changes)])
        self.assertEqual(measure.summary(self.db,1)['measured'],0)
        self.assertEqual(coverage(self.db,1)[12]['searches'],{'pending':5})
        record(self.db,1,[dict(item,stop='stalled',loaded=6)])
        self.assertEqual(measure.summary(self.db,1)['gaps'],1)
        self.assertFalse(coverage(self.db,1)[12]['complete'])
        with self.assertRaisesRegex(ValueError,'preserve'):
            record(self.db,1,[dict(item,stop='empty',loaded=0,hits=[])])
        self.assertEqual(coverage(self.db,1)[12]['clips'],1)
        record(self.db,1,[item])
        self.assertEqual(measure.summary(self.db,1)['gaps'],0)

    def test_reopen_after_checkpoint(self):
        from discovery import measure
        item=dict(job='12-0',actor='operator',stop='limit',loaded=13,outside=1,missing=0,
                  hits=[[f'https://x.com/a/status/{i}',self.hit[1],'other','result'] for i in range(10)])
        record(self.db,1,[item])
        self.db.close()
        db=review.connect()
        self.addCleanup(db.close)
        init(db)
        depth=measure.summary(db,1)
        self.assertEqual(depth['queries'][0]['attempts'][0]['checked'],11)
        self.assertEqual(depth['queries'][0]['states'],['sampled'])
        self.assertEqual(depth['measured'],1)
        self.assertEqual(coverage(db,1)[12]['searches']['pending'],4)
