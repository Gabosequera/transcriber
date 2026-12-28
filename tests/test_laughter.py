"""Los silencios de `laughter` son los mismos que daba pydub, sin repasar el audio entero por cada milisegundo."""
import unittest
from importlib.util import find_spec

import numpy as np


@unittest.skipUnless(find_spec("pydub") and find_spec("librosa"), "Requiere las dependencias de audio")
class SilenceTests(unittest.TestCase):
    RATE = 16000

    def both(self, pcm):
        from pydub import AudioSegment
        from pydub.silence import detect_silence

        from laughter import _silences

        dub = AudioSegment(pcm.tobytes(), sample_width=2, frame_rate=self.RATE, channels=1)
        return _silences(pcm, self.RATE), detect_silence(dub, min_silence_len=270, silence_thresh=-35)

    def test_the_same_silences_as_pydub(self):
        random, found = np.random.default_rng(5), 0
        # El último milisegundo casi nunca llega entero, y un archivo puede durar justo lo que un silencio.
        for size in (0, 700, 4319, 4320, 4321, 4327, 4328, 4329, 4335, 4336, 40000, 63993, 64007, 64008, 64009):
            for level in (150, 580, 600, 3000):   # -35 dB son unos 583
                pcm = random.normal(0, level, size)
                for start in random.integers(0, max(1, size), 5):
                    pcm[start:start + random.integers(1000, 12000)] *= random.choice([0, 0.05, 0.5])
                pcm = np.clip(pcm, -32768, 32767).astype("int16")
                with self.subTest(size=size, level=level):
                    mine, theirs = self.both(pcm)
                    self.assertEqual(mine, theirs)
                    found += len(mine)
        self.assertGreater(found, 40)

    def test_full_scale_and_total_silence(self):
        for value in (0, 32767, -32768):
            mine, theirs = self.both(np.full(self.RATE * 2 + 5, value, dtype="int16"))
            self.assertEqual(mine, theirs)
        self.assertEqual(self.both(np.zeros(self.RATE, dtype="int16"))[0], [[0, 1000]])


if __name__ == "__main__":
    unittest.main()
