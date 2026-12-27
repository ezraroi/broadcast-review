from pathlib import Path
import sqlite3
import tempfile
import unittest

import rss


def feed(*ids, prefix='story', etag=None):
    items = ''.join(f'<item><guid>{i}</guid><link>https://example.org/{prefix}/{i}</link>'
                    '<title>חדשות 13 secret</title><pubDate>Sun, 27 Dec 2026 08:00:00 GMT</pubDate></item>'
                    for i in ids)
    return 200, f'<rss><channel>{items}</channel></rss>'.encode(), {'ETag': etag}


class RssPilot(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        rss.init(self.db)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)

    def sample(self, *responses, morning=False):
        replies = iter(responses)
        feeds = dict(list({'one':'https://example.org/feed', 'two':'https://example.org/b',
                           'three':'https://other.example/feed'}.items())[:len(responses)])
        rss.collect(self.db, feeds, morning, lambda url, prior: next(replies))
        return rss.report(self.db, self.folder)

    def test_merge_across_sections_but_not_publishers(self):
        r = self.sample(feed(1), feed(1, prefix='other'), feed(1))
        self.assertEqual(r['distinct'], 2)
        self.assertEqual(self.sample(feed(1))['added'], 0)
        page = (self.folder / 'report.html').read_text()
        self.assertIn('other/1', page)
        self.assertIn('story/1', page)
        self.assertNotIn('secret', page)
        self.assertIn('13', page)

    def test_cached_and_failed_reads(self):
        self.sample(feed(1, etag='test'))
        r = self.sample((403, b'', {}), feed(1))
        self.assertEqual(r['sources']['one'], 'HTTP 403')
        self.assertEqual(r['distinct'], 1)
        r = self.sample((304, b'', {}))
        self.assertEqual((r['distinct'], r['added']), (1, 0))
        self.assertIn('אין חפיפה', self.sample(feed(2))['sources']['one'])

    def test_morning_misses_and_failure_exclusion(self):
        self.sample(feed(1), feed(3), morning=True)
        self.sample(feed(1, 2), (403, b'', {}))
        r = self.sample(feed(1, 4), feed(3), morning=True)
        self.assertEqual(r['comparison'], dict(start=1, end=3, seen=2, missed=1,
                                                included=1, excluded=1))
        self.assertIsNone(self.sample(feed(4), morning=True)['comparison'])

    def test_invalid_items_and_unsafe_input(self):
        code, data, headers = feed(1, 2)
        bad = data.replace(b'https://example.org/story/1', b'javascript:alert(1)')
        r = self.sample((code, bad, headers))
        self.assertEqual((r['distinct'], r['sources']['one']), (1, 'partial'))
        self.assertEqual(self.sample(feed())['sources']['one'], 'empty')
        for payload in [b'<html/>', b'<!DOCTYPE rss><rss/>', b'x'*(rss.LIMIT+1)]:
            with self.assertRaises(ValueError):
                rss.parse(payload)
        with self.assertRaises(ValueError):
            rss.check_url('file:///tmp/a', feed=True)

    def test_redirect_restriction(self):
        h = rss.FeedRedirect()
        req = rss.Request('https://example.org/feed/')
        self.assertIsNone(h.redirect_request(req, None, 301, '', {}, 'https://evil.example/feed'))
        self.assertEqual(h.redirect_request(req, None, 301, '', {}, 'https://example.org/feed').full_url,
                         'https://example.org/feed')

    def test_manual_events_distinct_from_publications(self):
        self.sample(feed(1, 2))
        self.assertIsNone(rss.event_metrics(self.db, self.folder))
        path = self.folder / 'events.csv'
        path.write_text('https://example.org/story/1,a,13,0\nhttps://example.org/story/2,a,13,1\n')
        self.assertEqual(rss.event_metrics(self.db, self.folder),
                         dict(publications=2, events=1, original=1, channels={'12':0,'13':1,'14':0}))
        path.write_text('https://example.org/story/999,a,13,1\n')
        with self.assertRaises(ValueError):
            rss.event_metrics(self.db, self.folder)

    def test_publication_windows_do_not_count_discovery_as_freshness(self):
        self.sample(feed(1,2,3,4,5,6), feed(1,6))
        start = 2000000000
        for guid, age in enumerate([0, 86399, 86400, 172800, -1, 100], 1):
            self.db.execute('UPDATE hits SET published=? WHERE guid=?',(start-age,str(guid)))
        self.db.execute("UPDATE hits SET published=published-1 WHERE guid='6' AND poll=2")
        self.assertEqual(rss.freshness(self.db,1,start),
                         dict(last24=2,last48=3,older=1,future=1,conflict=1))
