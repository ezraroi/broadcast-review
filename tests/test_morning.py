from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import morning
import review


class MorningTest(unittest.TestCase):
    def test_continuity(self):
        with TemporaryDirectory() as tmp, patch.object(review,'DATA',Path(tmp)):
            db=review.connect()
            self.assertEqual(morning.briefing(db)['cases'],[])
            db.execute("INSERT INTO cases(channel,digest,seconds) VALUES(12,'example',10)")
            db.commit()
            self.assertTrue(morning.briefing(db)['cases'][0]['needs_review'])
            review.review(db,1,dict(title='test',color='orange',finding='test',missing='context'))
            db.close()
            db=review.connect()
            self.assertEqual(morning.briefing(db)['cases'][0]['question'],'context')
            review.decide(db,1,'declined','reason')
            self.assertEqual(morning.briefing(db)['cases'],[])
            self.assertEqual(morning.briefing(db,1)['cases'][0]['history'][-1]['note'],'reason')
            with self.assertRaises(ValueError):
                morning.briefing(db,999)
            db.close()
