import os
import tempfile
import unittest
import wave

import numpy as np

from backend.services.video_editor.transcribe import load_wav16k


def _write(path, rate=16000, channels=1, samples=(0, 16384, -32768)):
    with wave.open(path, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(np.array(samples, dtype=np.int16).tobytes())


class LoadWav16kTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def test_16k_mono_becomes_float_samples(self):
        p = os.path.join(self.dir, "a.wav")
        _write(p)
        out = load_wav16k(p)
        self.assertEqual(out.dtype, np.float32)
        np.testing.assert_allclose(out, [0.0, 0.5, -1.0])

    def test_other_formats_and_bad_files_pass_through(self):
        p = os.path.join(self.dir, "b.wav")
        _write(p, rate=44100)
        self.assertEqual(load_wav16k(p), p)
        bad = os.path.join(self.dir, "c.mp3")
        with open(bad, "wb") as f:
            f.write(b"not a wav")
        self.assertEqual(load_wav16k(bad), bad)


if __name__ == "__main__":
    unittest.main()
