import base64
import io
import unittest
import wave
from unittest.mock import patch,Mock

import source_lookup as lookup


class Lookup(unittest.TestCase):
    def test_original_hebrew(self):
        link='https://www.youtube.com/api/timedtext?lang=iw'
        for lang in ('iw-orig','he-orig','iw','he'):
            item=dict(automatic_captions={lang:[dict(ext='json3',url=link)]})
            self.assertEqual(lookup.track(item),('automatic_captions',lang,link))
        for bad in (link+'&tlang=he','https://example.org',link.replace('https:', 'http:')):
            with self.assertRaisesRegex(ValueError,'no_hebrew_track'):
                lookup.track(dict(subtitles={'he':[dict(ext='json3',url=bad)]}))

    def test_partial_is_separate(self):
        events=[dict(tStartMs=5000,segs=[dict(utf8='החלון פתוח')])]
        self.assertFalse(lookup.matches(events,'חלון סגור'))
        self.assertEqual(lookup.matches(events,'חלון סגור',partial=True)[0]['seconds'],5)

    def test_cross_cue(self):
        events=[dict(tStartMs=1200,segs=[dict(utf8='שָלוֹם,')]),
                dict(tStartMs=2000,segs=[dict(utf8=' עולם!')])]
        self.assertEqual(lookup.matches(events,'שלום עולם')[0]['seconds'],1.2)
        events[1]['tStartMs']=30000
        self.assertEqual(lookup.matches(events,'שלום עולם'),[])
        with self.assertRaisesRegex(ValueError,'empty_track'):
            lookup.matches([],'שלום')

    @patch('source_lookup.subprocess.run')
    def test_window(self,run):
        video='a'*11
        for args in [(video,-1,1),(video,0,11),('https://example.org',0,1)]:
            with self.assertRaises(ValueError):
                lookup.audio(*args)
        run.assert_not_called()
        run.return_value=Mock(stdout=bytes(32000))
        with wave.open(io.BytesIO(base64.b64decode(lookup.audio(video,12,1)))) as wav:
            self.assertEqual(wav.getnframes(),16000)
        run.return_value.stdout=bytes(1000)
        with self.assertRaisesRegex(ValueError,'short_audio'):
            lookup.audio(video,12,1)
