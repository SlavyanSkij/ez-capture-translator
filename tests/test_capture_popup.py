import ctypes
from ctypes import wintypes
import sys
import tkinter as tk
import unittest

from capture_popup import CapturePopup, USER32


class CapturePopupTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.addCleanup(self.root.destroy)
        self.root.withdraw()
        self.palette = {
            'border': '#445566', 'surface': '#223344', 'text': '#ffffff',
            'muted': '#ccddee', 'accent': '#2277cc',
        }

    def make_popup(self, **options):
        popup = CapturePopup(self.root, (10, 10, 100, 100), self.palette,
                             lambda: None, lambda: None, lambda: None, **options)
        self.addCleanup(popup.destroy)
        return popup

    def test_game_popup_shows_and_updates_without_taking_foreground(self):
        USER32.GetForegroundWindow.restype = wintypes.HWND
        foreground = USER32.GetForegroundWindow()
        popup = self.make_popup(game_mode=True)
        self.root.update()
        self.assertTrue(popup.window.winfo_viewable())
        self.assertNotEqual(USER32.GetForegroundWindow(), popup.handle)
        self.assertEqual(USER32.GetForegroundWindow(), foreground)
        self.assertTrue(popup.outside_click.bounds_only)

        popup.show('Part of the translation')
        popup.show('Finished translation', ready=True)
        self.root.update()
        self.assertEqual(USER32.GetForegroundWindow(), foreground)

    def test_game_popup_supports_style_and_previous_translation(self):
        popup = self.make_popup(game_mode=True, font_size=16, opacity=.8,
                                placement='bottom-right', width=400)
        popup.show('Current', ready=True, previous_text='Earlier')
        self.root.update()
        self.assertEqual(popup.font.cget('size'), 16)
        self.assertAlmostEqual(popup.window.attributes('-alpha'), .8, places=2)
        rect = wintypes.RECT()
        self.assertTrue(USER32.GetWindowRect(popup.handle, ctypes.byref(rect)))
        self.assertEqual(rect.right - rect.left, min(400, popup.area[2] - popup.area[0]))
        self.assertEqual((rect.right, rect.bottom), (popup.area[2] - 16, popup.area[3] - 16))
        self.assertEqual(popup.text.get('1.0', 'end-1c'), 'Current\n\nEarlier')
        popup.show('Next')
        self.assertEqual(popup.text.get('1.0', 'end-1c'), 'Next')

    def test_click_through_toggle_preserves_no_activate(self):
        USER32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        popup = self.make_popup(game_mode=True, click_through=True)
        self.assertEqual(USER32.GetWindowLongW(popup.handle, -20) & 0x08080020, 0x08080020)
        popup.set_click_through(False)
        self.assertEqual(USER32.GetWindowLongW(popup.handle, -20) & 0x08080020, 0x08080000)
        popup.set_click_through(True)
        self.assertEqual(USER32.GetWindowLongW(popup.handle, -20) & 0x08080020, 0x08080020)

    @unittest.skipIf(sys.getwindowsversion().build < 19041, 'Requires Windows 10 version 2004')
    def test_game_popup_excludes_itself_from_compatible_windows_capture(self):
        USER32.GetWindowDisplayAffinity.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        popup = self.make_popup(game_mode=True)
        affinity = wintypes.DWORD()
        self.assertTrue(USER32.GetWindowDisplayAffinity(popup.handle, ctypes.byref(affinity)))
        self.assertEqual(affinity.value, 0x11)
