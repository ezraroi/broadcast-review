import unittest
try:
    import numpy as np
except ImportError:
    np = None

@unittest.skipIf(np is None, 'Optional numpy offline trial')
class TrialTest(unittest.TestCase):
    def test_digital_silence_boundaries(self):
        from continuity_trial import detect
        x = np.ones(5000, dtype=np.int16)
        x[7:1287] = 0
        x[-1279:] = 0
        self.assertEqual(detect(x), [(7,1287)])

    def test_low_signal_is_not_zero(self):
        from continuity_trial import detect, weak_signals
        x = np.full(16000,1000,dtype=np.int16)
        x[8000:9600] = 10
        self.assertFalse(detect(x))
        self.assertIn((8000,9600,'low'), weak_signals(x))

    def test_no_double_count(self):
        from continuity_trial import windows
        answers={'a':dict(times='00:00:00,100 --> 00:00:03,000'),
                 'b':dict(times='00:00:06,100 --> 00:00:09,000')}
        self.assertEqual(windows(answers,10,answers),[[0,10]])
