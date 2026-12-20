import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from model_download import (DEFAULT_MODEL, MODELS, UPSTREAM_FILENAME, VISION_ID, ModelFile,
                            download_model, find_model, model_file, verify_model)
from model_manager import ModelManager


CONTENT = b'local test only'
LIGHT = 'Q4_K_M'
TEST_MODEL = ModelFile('Test', 'example.gguf', len(CONTENT), hashlib.sha256(CONTENT).hexdigest())


class ModelTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.enterContext(patch.dict(MODELS, {LIGHT: TEST_MODEL}))

    def test_existing_names_and_model_selection_are_independent(self):
        old = self.folder / UPSTREAM_FILENAME
        old.write_bytes(b'old model')
        self.assertEqual(find_model(self.folder), old)
        self.assertIsNone(find_model(self.folder, LIGHT))
        with self.assertRaises(KeyError):
            find_model(self.folder, '../other.gguf')
        for key in (LIGHT, VISION_ID):
            with self.subTest(key=key):
                path = self.folder / model_file(key).filename
                partial = path.with_suffix('.gguf.part')
                partial.write_bytes(CONTENT)
                options = dict(model_id=key, size=len(CONTENT), sha256=TEST_MODEL.sha256)
                cancelled = Event()
                self.assertIsNone(download_model(self.folder, lambda _: None, cancelled,
                                                 verify_progress=lambda _: cancelled.set(), **options))
                self.assertFalse(path.exists())
                self.assertEqual(partial.read_bytes(), CONTENT)
                with patch('model_download.urlopen', side_effect=AssertionError):
                    self.assertEqual(download_model(self.folder, lambda _: None, Event(), **options), path)
                self.assertEqual(find_model(self.folder, key), path)
                self.assertEqual(old.read_bytes(), b'old model')

    def test_checks_existing_files_without_deleting_them(self):
        path = self.folder / TEST_MODEL.filename
        path.write_bytes(CONTENT)
        self.assertEqual(verify_model(self.folder, LIGHT, Event()), path)
        for bad in (CONTENT[::-1], b'x'):
            path.write_bytes(bad)
            with self.assertRaises(RuntimeError):
                verify_model(self.folder, LIGHT, Event())
            self.assertEqual(path.read_bytes(), bad)

    def test_cancel_before_connect_preserves_partial(self):
        partial = self.folder / (TEST_MODEL.filename + '.part')
        partial.write_bytes(CONTENT[:2])
        cancelled = Event()
        with patch('model_download.urlopen', side_effect=AssertionError):
            self.assertIsNone(download_model(self.folder, lambda _: cancelled.set(), cancelled, model_id=LIGHT))
        self.assertEqual(partial.read_bytes(), CONTENT[:2])

    def test_dialog_verified_switch_and_deletion_guards(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        dialog = tk.Toplevel(root)
        dialog.withdraw()
        app = SimpleNamespace(model_id=DEFAULT_MODEL, needs_model=False, model_downloading=False,
                              busy=False, capturing=False, ocr_mode='normal',
                              translator=SimpleNamespace(folder=self.folder, vision_loaded=False))
        app.activate_model = Mock(side_effect=lambda key: setattr(app, 'model_id', key))
        old = self.folder / UPSTREAM_FILENAME
        old.write_bytes(b'old model')
        light = self.folder / TEST_MODEL.filename
        light.write_bytes(CONTENT[::-1])
        manager = ModelManager(app, dialog)
        self.assertTrue(manager.remove.instate(('disabled',)))
        manager.picker.current(manager.ids.index(LIGHT))
        manager.refresh()

        def activate():
            manager.activate.invoke()
            deadline = monotonic() + 3
            while manager.cancelled is not None and monotonic() < deadline:
                root.update()
                sleep(0.01)
            self.assertIsNone(manager.cancelled)

        activate()
        app.activate_model.assert_not_called()
        light.write_bytes(CONTENT)
        activate()
        app.activate_model.assert_called_once_with(LIGHT)
        self.assertTrue(manager.remove.instate(('disabled',)))
        manager.picker.current(manager.ids.index(DEFAULT_MODEL))
        manager.refresh()
        with patch('model_manager.messagebox.askyesno', side_effect=[False, True]):
            manager.remove.invoke()
            self.assertTrue(old.exists())
            manager.remove.invoke()
            self.assertFalse(old.exists())
        self.assertEqual(light.read_bytes(), CONTENT)
        app.translator.vision_loaded = True
        self.assertTrue(manager.protected(VISION_ID))
