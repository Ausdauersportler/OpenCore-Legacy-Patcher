import unittest

from tests import graphics_audio_golden


class GraphicsAudioGoldenMatrixTest(unittest.TestCase):
    def test_build_graphics_audio_matches_golden_matrix(self):
        count, failures = graphics_audio_golden.verify_matrix()
        self.assertEqual([], failures, f"{len(failures)} golden matrix failures in {count} cases:\n" + "\n".join(failures[:50]))


if __name__ == "__main__":
    unittest.main()
