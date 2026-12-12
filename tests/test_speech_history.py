import json
from threading import Event
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import Mock, patch

from app_tools import AppTools
from output_tools import speak_text
from workspace_data import HistoryEntry
from workspace_dialogs import open_history


class SpeechAndHistoryTests(unittest.TestCase):
    def test_speech_validation_and_stop(self):
        app = AppTools()
        app.load_speech_settings({'speech_rate': True, 'speech_voice': []})
        self.assertEqual((app.speech_rate, app.speech_voice), (0, ''))
        app.load_speech_settings({'speech_rate': 2, 'speech_voice': 'Test voice'})
        self.assertEqual((app.speech_rate, app.speech_voice), (2, 'Test voice'))
        process = app.speech_process = Mock()
        process.poll.return_value = None
        app.stop_speech()
        process.terminate.assert_called_once()
        self.assertIsNone(app.speech_process)

    def test_voice_and_rate_are_not_executable_arguments(self):
        finished = Event()
        data = {}

        def receive(input):
            data.update(json.loads(input))
            finished.set()

        with patch('output_tools.subprocess.Popen') as popen:
            popen.return_value.communicate.side_effect = receive
            speak_text('Test', 'en', voice='Test voice', rate=-2)
            self.assertTrue(finished.wait(2))
        self.assertNotIn('Test voice', ' '.join(popen.call_args.args[0]))
        self.assertEqual(data, dict(text='Test', language='en', voice='Test voice', rate=-2))

    def test_history_loads_more_and_copies_source(self):
        root = tk.Tk()
        self.addCleanup(root.destroy)
        root.withdraw()
        data = Mock()
        data.history_profiles.return_value = []
        data.history.return_value = [HistoryEntry(i, 1, f'Source {i}', 'Перевод', 'en', 'ru', False, '')
                                     for i in range(1, 102)]
        palette = dict.fromkeys(('background', 'text', 'surface', 'border', 'control', 'hover', 'accent'), 'white')
        copied = []
        dialog = open_history(root, data, palette=palette, on_open=lambda _: None, on_copy=copied.append)

        def widgets(parent):
            for widget in parent.winfo_children():
                yield widget
                yield from widgets(widget)

        tree = next(w for w in widgets(dialog) if isinstance(w, ttk.Treeview))
        buttons = {w.cget('text'): w for w in widgets(dialog) if isinstance(w, ttk.Button)}
        self.assertEqual(len(tree.get_children()), 100)
        buttons['Ещё 100'].invoke()
        self.assertEqual(len(tree.get_children()), 101)
        tree.selection_set('101')
        buttons['Копировать оригинал'].invoke()
        self.assertEqual(copied, ['Source 101'])
