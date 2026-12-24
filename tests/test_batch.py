import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import review as r

class Batch(unittest.TestCase):
    def test_partial_then_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            queue=root/'inbox.txt'
            queue.write_text('12 https://x.com/a/status/1\n14 https://x.com/b/status/2\n')
            def fake(args):
                if str(args[0])=='yt-dlp':
                    if fail and args[-1].endswith('/1'):
                        raise ValueError('offline')
                    Path(args[args.index('-o')+1].replace('%(ext)s','wav')).write_bytes(b'test')
                else:
                    with r.wave.open(str(args[-1]),'wb') as f:
                        f.setparams((1,2,16000,0,'NONE','not compressed'))
                        f.writeframes(bytes(16000 if fail else 32000))
            def draft(wav,prefix,model):
                out=prefix.with_suffix('.srt')
                out.write_text('00:00 --> 00:01')
                return out
            with patch.object(r,'DATA',root),patch.object(r,'execute',fake),patch.object(r,'transcribe',draft),patch.object(sys,'argv',['review.py','batch',str(queue)]):
                fail=True
                self.assertEqual(r.main(),1)
                self.assertIn('offline',(root/'report.html').read_text())
                fail=False
                self.assertEqual(r.main(),0)
                self.assertEqual(r.main(),0)
                self.assertNotIn('offline',(root/'report.html').read_text())
                self.assertEqual((root/'report.html').read_text().count('<audio'),2)
