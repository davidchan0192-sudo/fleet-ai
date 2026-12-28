"""The same as test_release_resume, after a killed --full; a file of its own so that both can run at once."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from test_release_resume import ResumeCase  # noqa: E402


class ResumeFull(ResumeCase):
    def test_a_killed_full_refresh(self):
        self.assertGreater(self.every_kill("rehearse", full=True), 0)

    def test_a_full_refresh_killed_after_a_completed_release(self):
        self.assertGreater(self.every_kill("rehearse", full=True, released=True), 0)


if __name__ == "__main__":
    unittest.main()
