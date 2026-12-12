import ctypes
from ctypes import wintypes
import tkinter as tk
import unittest
from types import SimpleNamespace

from PIL import Image, ImageDraw

from capture_popup import CapturePopup, USER32, GWL_EXSTYLE, WS_EX_NOACTIVATE, WS_EX_TRANSPARENT
from game_capture import RegionWatcher
from tools_panel import parse_overlay


class OverlayOptionsTests(unittest.TestCase):
    def test_invalid_values_fall_back_to_defaults(self):
        self.assertEqual(parse_overlay({'interval': 0, 'size': 100, 'color': [],
                                        'background': False}), parse_overlay(None))
        self.assertEqual(parse_overlay({'background': 0})['background'], 0)

    def test_small_glyph_change_is_detected(self):
        watcher = RegionWatcher()
        frame = Image.new('L', (160, 64))
        watcher.ready(frame, 0)
        self.assertTrue(watcher.ready(frame, .6))
        ImageDraw.Draw(frame).rectangle((25, 30, 29, 34), fill=255)
        self.assertFalse(watcher.ready(frame, .9))
        self.assertTrue(watcher.ready(frame, 1.5))
        self.assertFalse(watcher.ready(frame, 2.1))


class PopupInteractionsTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)

    def popup(self, **kwargs):
        colors = {'surface': '#182331', 'border': '#394657', 'text': '#ffffff', 'accent': '#66bbaa'}
        popup = CapturePopup(self.root, (10, 10, 300, 90), colors, lambda: None, lambda: None,
                             lambda: None, **kwargs)
        self.addCleanup(popup.destroy)
        return popup

    def test_pin_zoom_and_original(self):
        popup = self.popup(original=lambda: 'Original', animations=True)
        popup.show('Result', ready=True)
        popup.toggle_pin()
        self.assertTrue(popup.pinned)
        popup.toggle_original()
        self.assertEqual(popup.text.get('1.0', 'end-1c'), 'Result\n\nOriginal')
        popup.zoom(SimpleNamespace(delta=120))
        self.assertEqual(popup.font.cget('size'), 13)
        popup.show('Next')
        self.assertFalse(popup.expanded)
        self.assertEqual(popup.text.get('1.0', 'end-1c'), 'Next')

    def test_subtitles_preserve_focus_and_opacity(self):
        foreground = USER32.GetForegroundWindow()
        popup = self.popup(game_mode=True, overlay=parse_overlay({}), click_through=True)
        popup.show('Translation', ready=True)
        self.root.update()
        for handle in (popup.handle, popup.back_handle):
            mask = WS_EX_TRANSPARENT | WS_EX_NOACTIVATE
            self.assertEqual(USER32.GetWindowLongW(handle, GWL_EXSTYLE) & mask, mask)
            rect = wintypes.RECT()
            self.assertTrue(USER32.GetWindowRect(handle, ctypes.byref(rect)))
            self.assertEqual((rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top), popup.geometry)
        self.assertEqual(foreground, USER32.GetForegroundWindow())
        self.assertAlmostEqual(popup.backdrop.attributes('-alpha'), .65, places=2)
        self.assertEqual(popup.window.attributes('-alpha'), 1)
        popup.set_overlay(parse_overlay({'background': 0}))
        self.assertEqual(popup.backdrop.attributes('-alpha'), 0)
        popup.set_click_through(False)
        self.root.update()
        self.assertIsNone(popup.backdrop)
        self.assertTrue(popup.text.winfo_viewable())
        popup.set_click_through(True)
        self.root.update()
        self.assertTrue(popup.canvas.winfo_viewable())
        self.assertEqual(foreground, USER32.GetForegroundWindow())
