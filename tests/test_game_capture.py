import unittest

from PIL import Image

from game_capture import RegionWatcher, relative_region, restore_region


class GameCaptureTest(unittest.TestCase):
    def test_region_stays_relative_to_window_after_resize_and_move(self):
        saved = relative_region((-900, 600, -300, 800), (-1000, 0, 0, 1000))
        self.assertEqual(restore_region(saved, (0, 0, 2000, 1000)), (200, 600, 1400, 800))
        self.assertIsNone(relative_region((-1001, 600, -300, 800), (-1000, 0, 0, 1000)))
        self.assertIsNone(restore_region([0, 'bad', 1, 1], (0, 0, 100, 100)))

    def test_waits_until_image_settles_and_does_not_repeat(self):
        watcher = RegionWatcher()
        first = Image.new('RGB', (160, 64), 'black')
        second = Image.new('RGB', (160, 64), 'white')
        self.assertFalse(watcher.ready(first, 0))
        self.assertFalse(watcher.ready(second, 0.3))
        self.assertFalse(watcher.ready(second, 0.6))
        self.assertTrue(watcher.ready(second, 0.8))
        self.assertFalse(watcher.ready(second, 1.2))
        self.assertFalse(watcher.ready(first, 2.0))
        self.assertTrue(watcher.ready(first, 2.6))
