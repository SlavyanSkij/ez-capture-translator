import unittest
from unittest.mock import Mock, patch

from performance import Performance


class ResourceTests(unittest.TestCase):
    def setUp(self):
        app = self.app = Performance()
        app.backend_mode, app.cpu_threads, app.gpu_layers = 'auto', None, None
        app.window = Mock()
        app.busy = app.ocr_capture_pending = app.model_downloading = False
        app.init_resources('.', {'idle_minutes': 1})
        app.memory_cache, app.ocr_cache = {}, {}
        app.recognizer = object()
        app.last_use = 100

    def test_profiles_and_legacy_settings(self):
        app = self.app
        for profile, threads in [('eco', 2), ('game', 2), ('balanced', 4), ('max', 8)]:
            with patch('performance.os.cpu_count', return_value=24):
                app.init_resources('.', {'performance_profile': profile})
                engine = app.translator
                self.assertEqual(engine.cpu_threads, threads)
                self.assertEqual(engine.gaming, profile == 'game')
                self.assertEqual(engine.backend_mode, 'cpu' if profile == 'eco' else 'auto')
        app.gpu_layers = 11
        app.init_resources('.', {})
        self.assertEqual(app.profile, 'custom')
        self.assertEqual(app.translator.gpu_layer_limit, 11)

    def test_pressure_only_changes_automatic_gaming_start(self):
        app = self.app
        app.init_resources('.', {'performance_profile': 'game'})
        with patch('engine.available_vram', return_value=6144):
            self.assertEqual(len(app.translator.backend_options()), 1)
            self.assertIn('none', app.translator.backend_options()[0])
            app.init_resources('.', {'performance_profile': 'balanced'})
            self.assertEqual(app.translator.backend_options()[0][1], 'auto')
        app.init_resources('.', {'performance_profile': 'game'})
        for value in (None, 9840):
            with patch('engine.available_vram', return_value=value):
                self.assertEqual(len(app.translator.backend_options()), 2)

    def test_idle_only_after_work(self):
        app = self.app
        old = app.translator
        with patch('performance.monotonic', return_value=161):
            for flag in ('busy', 'ocr_capture_pending', 'warming', 'model_downloading'):
                setattr(app, flag, True)
                app.check_idle()
                self.assertFalse(old.closed.is_set())
                setattr(app, flag, False)
            app.check_idle()
        self.assertTrue(old.closed.is_set())
        self.assertIsNone(app.recognizer)
        self.assertFalse(app.translator.closed.is_set())

    def test_never_does_not_prevent_manual_release(self):
        app = self.app
        app.idle_minutes = 0
        app.check_idle()
        self.assertIsNotNone(app.recognizer)
        app.busy = True
        app.release_resources()
        self.assertTrue(app.release_pending)
        app.busy = False
        app.check_idle()
        self.assertIsNone(app.recognizer)
