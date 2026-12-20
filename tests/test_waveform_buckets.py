import io
import unittest
from unittest.mock import Mock, patch

import numpy as np

from medios import _envolvente_stream


class WaveformIntervals(unittest.TestCase):
    def test_exact_partition_across_chunks_padding_and_overshoot(self):
        rng = np.random.default_rng(86)
        for total, size, bins in [
            (480003, 480003, 127),
            (330019, 320003, 4000),
            (140019, 150001, 4000),
            (21, 17, 97),
            (100, 100, 100),
            (2, 10, 1),
        ]:
            with self.subTest(total=total, size=size, bins=bins):
                samples = rng.integers(-32768, 32768, size=size, dtype="<i2")
                process = Mock(stdout=io.BytesIO(samples.tobytes()))
                with patch("medios._popen", return_value=process):
                    result = _envolvente_stream([], total, bins)
                process.wait.assert_called_once()
                self.assertTrue(process.stdout.closed)
                ids = np.minimum(np.arange(size) * bins // total, bins - 1)
                boundaries = np.searchsorted(ids, np.arange(bins + 1))
                expected = []
                for i in range(bins):
                    chunk = (
                        samples[boundaries[i] : boundaries[i + 1]].astype(float) / 32768
                    )
                    expected.append(
                        (chunk.min(), chunk.max(), np.sqrt(np.mean(chunk * chunk)))
                        if len(chunk)
                        else (0, 0, 0)
                    )
                np.testing.assert_allclose(result, expected, rtol=1e-6)
