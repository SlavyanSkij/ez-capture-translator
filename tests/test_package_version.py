from pathlib import Path
import unittest

from release_notes import VERSION
from tools.build_update import release_version


class PackageVersionTests(unittest.TestCase):
    def test_setup_and_patch_follow_first_release(self):
        notes = Path(__file__).resolve().parents[1] / 'release_notes.py'
        self.assertEqual(release_version(notes.read_bytes()), VERSION)
        self.assertEqual(release_version(b'RELEASES = (("2.3.4", "new"), ("1.0", "old"))'), '2.3.4')

    def test_reject_invalid_version_before_embedding_in_setup(self):
        with self.assertRaises(ValueError):
            release_version(b'RELEASES = (("1.9-beta", "test"),)')
