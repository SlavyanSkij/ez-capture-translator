import unittest

from update_check import latest_version, release_url


class UpdateCheckTest(unittest.TestCase):
    def test_only_newer_stable_releases_are_offered(self):
        for tag in ('v0.22', 'v0.22.1', 'v1.0'):
            self.assertEqual(latest_version({'tag_name': tag}, '0.21'), tag[1:])
        for tag in ('v0.21.0', 'v0.0.19', 'v0.22-beta', 'invalid', None):
            self.assertIsNone(latest_version({'tag_name': tag}, '0.21'))
        self.assertIsNone(latest_version({'tag_name': 'v0.80', 'draft': True}, '0.21'))
        self.assertIsNone(latest_version({'tag_name': 'v0.80', 'prerelease': True}, '0.21'))

    def test_release_links_only_point_to_the_projects_github(self):
        self.assertEqual(
            release_url('0.22'), 'https://github.com/SlavyanSkij/ez-capture-translator/releases/tag/v0.22'
        )
        self.assertIsNone(release_url('https://elsewhere.invalid'))
