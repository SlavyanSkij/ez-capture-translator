import ctypes
import gc
import json
import runpy
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

from capture_popup import GWL_EXSTYLE, USER32, WS_EX_NOACTIVATE, WS_EX_TRANSPARENT
from engine import TranslationCancelled
from update_check import UpdateOffer, UpdatePackage
from workspace_data import GlossaryEntry


class FakeTranslator:
    def __init__(self):
        self.closed = Event()
        self.calls = []
        self.release = Event()

    def translate(self, text, source, target, *, on_partial, on_stats, cancel_event, context, style):
        self.calls.append((text, source, target, context, style))
        on_partial('Начало')
        while not self.release.wait(0.01):
            if cancel_event.is_set():
                raise TranslationCancelled()
        on_stats({'first_token_seconds': 0.02, 'backend': 'gpu', 'gpu_layers': 8})
        return 'Готовый перевод'

    def close(self):
        self.closed.set()
        self.release.set()


class AppWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        script = Path(__file__).resolve().parents[1] / 'app.pyw'
        cls.app_class = runpy.run_path(str(script))['ScreenTranslator']

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        settings = Path(self.folder.name) / 'settings.json'
        settings.write_text(json.dumps({'update_notifications': False, 'auto_translate': False,
                                        'target_language': 'ru', 'detailed_timing': True,
                                        'store_history': True, 'warm_on_start': True, 'idle_minutes': 1,
                                        'persist_cache': True, 'dialogue_context': True}), encoding='utf-8')
        self.root = tk.Tk()
        with patch.object(self.app_class, 'register_hotkey', return_value=True):
            self.app = self.app_class(self.root, settings, check_model=False)
        self.addCleanup(self.close_app)
        self.backend = self.app.translator = FakeTranslator()

    def close_app(self):
        self.app.close()
        self.app = self.root = None
        gc.collect()

    def until(self, condition):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            self.root.update()
            if condition():
                return
            time.sleep(0.01)
        self.fail(f'Application did not reach expected state: {self.app.status.get()}')

    def output(self):
        return self.app.output.get('1.0', 'end-1c')

    def test_update_offer_can_be_reopened_and_cancelled(self):
        offer = UpdateOffer('0.31', UpdatePackage('https://github.com/test.zip', 100, 'a' * 64))
        self.app.update_notifications = True
        globals_ = self.app.receive_update.__globals__

        def fake_download(root, package, cancelled, progress):
            progress(42)
            cancelled.wait(2)
            return None

        with patch.dict(globals_, {'portable_build': lambda root: True, 'prepare_patch': fake_download}):
            self.app.receive_update(offer)
            self.app.update_button.invoke()
            self.assertIn('Скачать и установить', self.app.release_button.cget('text'))
            self.app.close_release_notes()
            self.assertFalse(self.app.update_unread())
            self.app.update_button.invoke()
            with patch.object(globals_['messagebox'], 'askyesno', return_value=True):
                self.app.release_button.invoke()
            dialog, progress, cancelled = self.app.update_download
            self.until(lambda: float(progress.cget('value')) == 42)
            next(button for button in self.walk_widgets(dialog)
                 if button.winfo_class() == 'TButton' and button.cget('text') == 'Отмена').invoke()
            self.until(lambda: self.app.update_download is None)
            self.assertTrue(cancelled.is_set())

    def test_manual_update_check_works_with_automatic_checks_disabled(self):
        offer = UpdateOffer('999.0', UpdatePackage('https://github.com/test.zip', 100, 'a' * 64))
        globals_ = self.app.receive_update.__globals__
        self.assertFalse(self.app.update_notifications)
        self.app.open_release_notes()
        check = Mock(side_effect=[offer, None, RuntimeError('Не удалось проверить обновления.')])
        with patch.dict(globals_, {'portable_build': lambda root: True, 'check_for_update': check}):
            for result, text in (
                (offer, ''),
                (None, 'У тебя последняя версия.'),
                (None, 'Не удалось проверить обновления.'),
            ):
                self.app.check_update_button.invoke()
                self.assertEqual(self.app.update_check_status.get(), 'Проверяю обновления…')
                self.until(lambda: not self.app.update_check_running)
                self.assertEqual(self.app.update_check_status.get(), text)
                self.assertEqual(bool(self.app.release_button.winfo_manager()), result is offer)
                if result is offer:
                    self.assertIn('Скачать и установить', self.app.release_button.cget('text'))

    def test_layout_guide_and_reset(self):
        self.root.geometry('1100x600')
        self.root.update()
        self.assertEqual(self.app.source.winfo_rooty(), self.app.output.winfo_rooty())
        self.root.geometry('580x540')
        self.root.update()
        self.assertGreater(self.app.output.winfo_rooty(), self.app.source.winfo_rooty())
        toolbar = self.app.capture_button.master
        self.assertFalse(any(w.winfo_class() == 'TMenubutton' for w in toolbar.winfo_children()))
        help_button = next(w for w in toolbar.winfo_children() if w['text'] == 'Как пользоваться')
        self.assertTrue(help_button.winfo_ismapped())
        help_button.invoke()
        self.root.update()
        dialog = next(w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel)
                      and w.title() == 'Быстрый старт')
        dialog.destroy()
        self.app.set_source_text('hello')
        self.app.clear_fields()
        self.assertEqual(self.app.editor_text(), '')
        self.assertIsNone(self.app.last_translation)

    def test_guide_shortcuts_open_requested_settings(self):
        for label, page in [('Клавиши захвата', 2), ('Перевод', 0), ('Внешний вид', 1),
                            ('Инструменты', 3), ('Клавиши для игр', None)]:
            self.app.guide()
            self.root.update()
            guide = self.app.guide_window
            widgets = list(self.walk_widgets(guide))
            self.assertTrue(any(self.app.shortcut.label in str(w['text']) for w in widgets
                                if w.winfo_class() == 'TLabel'))
            next(w for w in widgets if w.winfo_class() == 'TButton' and w['text'] == label).invoke()
            self.root.update()
            self.assertFalse(guide.winfo_exists())
            if page is None:
                self.assertTrue(self.app.overlay_keys_window.winfo_viewable())
                self.app.overlay_keys_window.destroy()
            else:
                dialog = self.app.settings_window
                self.assertEqual(dialog.tabs.current, page)
                self.assertTrue(dialog.tabs.pages[page].winfo_viewable())
                next(w for w in self.walk_widgets(dialog) if w.winfo_class() == 'TButton'
                     and w['text'] == 'Отмена').invoke()

    def test_language_search_recent_and_outside_click(self):
        self.root.update()
        for picker, query, expected in ((self.app.language_picker, 'италь', 'it'),
                                        (self.app.target_picker, 'uk', 'uk')):
            picker.event_generate('<ButtonPress-1>', x=5, y=5)
            self.root.update()
            menu = self.app.language_menu
            self.assertIsNotNone(menu)
            self.assertEqual(len(menu.codes), 151)
            menu.search.insert(0, query)
            self.assertEqual(menu.codes[0], expected)
            menu.choose()
            self.root.update()
            self.assertIsNone(self.app.language_menu)
        self.assertEqual((self.app.source_language, self.app.target_language), ('it', 'uk'))
        self.assertEqual(json.loads(self.app.settings_path.read_text())['recent_languages'], ['uk', 'it'])
        self.app.target_picker.event_generate('<ButtonPress-1>', x=5, y=5)
        self.root.update()
        self.assertEqual(self.app.language_menu.codes[:3], ['auto', 'uk', 'it'])
        self.app.source.event_generate('<ButtonPress-1>', x=5, y=5)
        self.assertIsNone(self.app.language_menu)

    def test_pointer_focus_and_keyboard_navigation(self):
        self.root.update()
        self.app.game_button.event_generate('<ButtonPress-1>', x=5, y=5)
        self.app.apply_theme()
        for style in ('TCheckbutton', 'TRadiobutton', 'Switch.TCheckbutton', 'Accent.TButton', 'Step4.TButton'):
            self.assertNotIn('.focus', str(self.app.style.layout(style)))
        self.root.focus_force()
        self.root.update()
        self.root.event_generate('<Tab>')
        self.root.update()
        self.assertIn('.focus', str(self.app.style.layout('TCheckbutton')))

    def test_switch_model_and_reload_settings(self):
        from model_download import SMALL_MODEL, MODELS
        folder = self.app.engine_folder = Path(self.folder.name)
        (folder / MODELS[SMALL_MODEL].filename).write_bytes(b'test')
        self.app.cache_result('old', 'cached')
        self.app.busy = True
        with self.assertRaises(ValueError):
            self.app.activate_model(SMALL_MODEL)
        self.app.busy = False
        self.app.activate_model(SMALL_MODEL)
        self.assertTrue(self.backend.closed.is_set())
        self.assertEqual(self.app.translator.model_id, SMALL_MODEL)
        self.assertFalse(self.app.memory_cache)
        self.assertEqual(json.loads(self.app.settings_path.read_text())['model_id'], SMALL_MODEL)

    def test_ocr_cache_is_bounded_and_clearable(self):
        reader = self.app.recognizer = Mock()
        reader.recognize_details.return_value = SimpleNamespace(text='test', uncertain=())
        image = Image.new('RGB', (24, 20))
        for lang in ['en', 'ru', 'en']:
            self.app.recognize_image(image, lang, 'normal')
        self.assertEqual(reader.recognize_details.call_count, 2)
        for value in range(24):
            self.app.recognize_image(Image.new('RGB', (24, 20), value), 'en', 'contrast')
        self.assertEqual(len(self.app.ocr_cache), 16)
        self.app.cache_result('key', 'abc')
        self.app.clear_caches()
        self.assertFalse(self.app.ocr_cache or self.app.memory_cache)

    def test_direct_image_translation_and_cache(self):
        self.app.ocr_mode = 'vision'
        self.backend.folder = Path(self.folder.name)
        self.backend.translate_image = Mock(return_value='Прямой перевод')
        image = Image.new('RGB', (110, 30))
        with patch.dict(self.app.process.__globals__, vision_available=lambda *_: True), \
                patch.object(self.app, 'recognize_image', side_effect=AssertionError):
            for _ in range(2):
                self.app.begin(image=image)
                self.until(lambda: not self.app.busy)
                self.assertEqual(self.output(), 'Прямой перевод')
                self.assertIs(self.app.last_image, image)
        self.backend.translate_image.assert_called_once()

    def test_settings_rapid_navigation(self):
        self.app.open_settings()
        self.root.update()
        tabs = self.app.settings_window.tabs
        for index in (2, 3, 0, 1):
            tabs.buttons[index].invoke()
            self.root.update()
        self.until(lambda: tabs.job is None)
        self.assertEqual(tabs.current, 1)
        self.assertEqual(tabs.track.coords(tabs.marker)[0], tabs.buttons[1].winfo_x() + 6)
        self.app.animations = False
        tabs.select(-1)
        self.assertEqual(tabs.current, 3)
        self.assertIsNone(tabs.job)

    def test_settings_save_desktop_options(self):
        self.app.open_settings()
        widgets = list(self.walk_widgets(self.app.settings_window))
        delay = next(w for w in widgets if w.winfo_class() == 'TCombobox' and '1 с' in w['values'])
        delay.current(0)
        next(w for w in widgets if w.winfo_class() == 'TButton' and w['text'] == 'Сохранить').invoke()
        self.assertEqual(self.app.delay, 300)
        data = json.loads(self.app.settings_path.read_text())
        self.assertEqual(data['delay_ms'], 300)
        self.assertTrue(data['persist_cache'])

    def test_history_and_game_mode_open_from_the_main_window(self):
        def click(label):
            next(widget for widget in self.walk_widgets(self.root)
                 if widget.winfo_class() == 'TButton' and widget.cget('text') == label).invoke()

        click('История')
        self.assertIn('translation_history', self.root.children)
        click('В играх')
        self.root.update()
        panel = self.app.tools_window
        controls = [widget for widget in self.walk_widgets(panel)
                    if widget.winfo_class() in ('TButton', 'TCheckbutton')]
        self.assertEqual([widget.cget('text') for widget in controls], [
            'Показывать перевод поверх игры', 'Клики проходят в игру', 'Горячие клавиши…',
        ])
        self.assertEqual(panel.children['content'].winfo_children(), controls)
        button = self.app.game_button
        self.assertIs(panel.winfo_toplevel(), self.root)
        self.assertEqual(panel.winfo_rootx()+panel.winfo_width(), button.winfo_rootx()+button.winfo_width())
        self.assertGreater(panel.winfo_rooty(), button.winfo_rooty()+button.winfo_height())
        controls[0].invoke()
        self.assertTrue(self.app.game_mode.get())
        controls[1].invoke()
        self.assertFalse(self.app.popup_interactive)
        self.assertIs(self.app.tools_window, panel)
        click('В играх')
        self.assertIsNone(self.app.tools_window)
        click('В играх')
        self.root.update()
        self.app.source.event_generate('<ButtonPress-1>', x=5, y=5)
        self.assertIsNone(self.app.tools_window)
        click('В играх')
        self.app.tools_window.children['content'].winfo_children()[2].invoke()
        self.assertIsNone(self.app.tools_window)
        dialog = self.app.overlay_keys_window
        entries = [widget for widget in self.walk_widgets(dialog) if widget.winfo_class() == 'TEntry']
        self.assertEqual([entry.get() for entry in entries], ['Ctrl+Alt+O', 'Ctrl+Alt+I'])
        entries[0].delete(0, 'end')
        next(widget for widget in self.walk_widgets(dialog)
             if widget.winfo_class() == 'TButton' and widget.cget('text') == 'Сохранить').invoke()
        self.assertIsNone(self.app.overlay_keys_window)
        self.assertIsNone(self.app.overlay_keys['toggle_game_mode'])
        settings = json.loads(self.app.settings_path.read_text())
        self.assertEqual(settings['overlay_keys']['toggle_game_mode'], '')

    def test_history_preference_saves_and_child_settings_restore_the_grab(self):
        self.app.open_settings()
        dialog = self.app.settings_window
        widgets = list(self.walk_widgets(dialog))
        buttons = {widget.cget('text') for widget in widgets if widget.winfo_class() == 'TButton'}
        self.assertNotIn('Перенос…', buttons)
        self.assertIn('Дополнительно…', buttons)
        self.assertNotIn('Окно перевода…', buttons)
        dialog.tabs.select(3)
        self.root.update()
        profiles = {'test-game': {'regions': {'Диалог': [0.1, 0.2, 0.9, 0.8]}}}
        self.app.game_profiles = profiles
        self.assertTrue(self.app.save_tool_settings({'game_profiles': profiles}))
        next(widget for widget in widgets if widget.winfo_class() == 'TButton'
             and widget.cget('text') == 'Дополнительно…').invoke()
        advanced = dialog.grab_current()
        self.assertEqual(advanced.title(), 'Дополнительные настройки')
        switches = [widget for widget in self.walk_widgets(advanced) if widget.winfo_class() == 'TCheckbutton']
        self.assertEqual([widget.cget('text') for widget in switches], ['Показывать время перевода и устройство'])
        self.assertFalse(any(widget.winfo_class() == 'TSpinbox' for widget in self.walk_widgets(advanced)))
        switches[0].invoke()
        next(widget for widget in self.walk_widgets(advanced) if widget.winfo_class() == 'TButton'
             and widget.cget('text') == 'Сохранить').invoke()
        self.assertEqual(dialog.grab_current(), dialog)
        settings = json.loads(self.app.settings_path.read_text())
        self.assertEqual(settings['game_profiles'], profiles)
        self.assertFalse(settings['detailed_timing'])
        self.assertTrue(settings['persist_cache'])
        next(widget for widget in widgets if widget.winfo_class() == 'TCheckbutton'
             and widget.cget('text') == 'Сохранять историю на этом компьютере').invoke()
        next(widget for widget in widgets if widget.winfo_class() == 'TButton'
             and widget.cget('text') == 'Сохранить').invoke()
        self.assertFalse(self.app.store_history)
        self.assertFalse(json.loads(self.app.settings_path.read_text())['store_history'])

    def test_original_button_is_only_enabled_for_an_image_result(self):
        button = self.app.original_button
        self.assertTrue(button.instate(['disabled']))
        self.app.replace(self.app.output, 'Первая строка', readonly=True)
        self.app.update_original_button()
        self.assertTrue(button.instate(['disabled']))
        self.app.last_image = Image.new('RGB', (40, 20))
        self.app.update_original_button()
        self.assertTrue(button.instate(['!disabled']))
        self.app.set_busy(True)
        self.assertTrue(button.instate(['disabled']))
        self.app.set_busy(False)
        self.assertTrue(button.instate(['!disabled']))
        button.invoke()
        comparison = next(window for window in self.root.winfo_children()
                          if isinstance(window, tk.Toplevel) and window.title() == 'Оригинал и перевод')
        comparison.destroy()

        self.app.workspace_data.record('Close', 'Закрыть', 'en', 'ru')
        self.app.open_history_entry(self.app.workspace_data.history()[0])
        self.assertTrue(button.instate(['disabled']))

    def test_tools_wait_for_the_game_before_repeating_the_capture(self):
        bounds = (10, 10, 250, 150)
        handle = 1234
        self.app.capture_window = handle
        self.app.last_capture_bounds = bounds
        foreground = self.app.handle
        with patch.dict(self.app.repeat_capture_from_tools.__globals__,
                        {'client_bounds': lambda window: bounds, 'foreground_window': lambda: foreground}):
            with patch.object(self.app, 'repeat_capture') as repeat:
                self.app.repeat_capture_from_tools()
                repeat.assert_not_called()
                self.assertIsNotNone(self.app.repeat_capture_job)
                self.assertIn('Вернись в игру', self.app.status.get())
                foreground = handle
                self.until(lambda: repeat.called)
                repeat.assert_called_once_with()
                self.assertIsNone(self.app.repeat_capture_job)

    @staticmethod
    def walk_widgets(parent):
        for child in parent.winfo_children():
            yield child
            yield from AppWorkflowTests.walk_widgets(child)

    def test_checkboxes_use_neutral_fill_and_toggle_in_both_themes(self):
        self.app.open_settings()
        self.root.update()
        frame = self.app.settings_window.winfo_children()[0]
        checkbox = next(child for child in self.walk_widgets(frame)
                        if child.winfo_class() == 'TCheckbutton' and child['text'] == 'Переводить после паузы при вводе')
        for theme in ('light', 'dark'):
            with self.subTest(theme=theme):
                self.app.theme = theme
                self.app.apply_theme()
                self.assertFalse(checkbox.instate(('selected',)))
                checkbox.invoke()
                self.assertTrue(checkbox.instate(('selected',)))
                self.until(lambda: checkbox.job is None)
                self.assertEqual(checkbox.progress, 1)
                image = self.app.checkbox_images['selected']
                checkbox.invoke()
                self.until(lambda: checkbox.job is None)
                self.assertEqual(checkbox.progress, 0)
                scale = image.height() / 15
                fill = tuple(self.root.tk.call(str(image), 'get', round(6 * scale), round(3 * scale)))
                expected = tuple(int(self.app.palette['control'][i:i + 2], 16) for i in (1, 3, 5))
                self.assertLessEqual(max(abs(actual - target) for actual, target in zip(fill, expected)), 6)
                mark = tuple(self.root.tk.call(str(image), 'get', round(6 * scale), round(9 * scale)))
                self.assertGreater(max(abs(pixel - background) for pixel, background in zip(mark, fill)), 50)

    def test_settings_dialog_restores_native_position_after_closing(self):
        self.app.open_settings()
        self.root.update()
        dialog = self.app.settings_window
        dialog.geometry('+420+300')
        self.root.update()
        handle = USER32.GetAncestor(dialog.winfo_id(), 2)
        moved = ctypes.wintypes.RECT()
        self.assertTrue(USER32.GetWindowRect(handle, ctypes.byref(moved)))
        dialog.tk.call(dialog.protocol('WM_DELETE_WINDOW'))
        self.assertEqual(json.loads(self.app.settings_path.read_text())['settings_window_position'],
                         [moved.left, moved.top])
        self.app.open_settings()
        self.root.update()
        handle = USER32.GetAncestor(self.app.settings_window.winfo_id(), 2)
        reopened = ctypes.wintypes.RECT()
        self.assertTrue(USER32.GetWindowRect(handle, ctypes.byref(reopened)))
        self.assertEqual((reopened.left, reopened.top), (moved.left, moved.top))

    def test_game_keys_and_history_restore_independent_positions(self):
        windows = (
            (lambda: self.app.edit_game_hotkeys(self.root), lambda: self.app.overlay_keys_window, (420, 230)),
            (self.app.show_translation_history, lambda: self.root.children['translation_history'], (640, 380)),
        )
        for open_window, get_window, (x, y) in windows:
            open_window()
            self.root.update()
            dialog = get_window()
            handle = USER32.GetAncestor(dialog.winfo_id(), 2)
            self.assertTrue(USER32.SetWindowPos(handle, None, x, y, 0, 0, 0x0015))
            self.root.update()
            dialog.destroy()
        stored = json.loads(self.app.settings_path.read_text())['dialog_positions']
        self.assertEqual(stored['game_keys'], [420, 230])
        self.assertEqual(stored['history'], [640, 380])
        for open_window, get_window, position in windows:
            open_window()
            self.root.update()
            handle = USER32.GetAncestor(get_window().winfo_id(), 2)
            rect = ctypes.wintypes.RECT()
            self.assertTrue(USER32.GetWindowRect(handle, ctypes.byref(rect)))
            self.assertEqual((rect.left, rect.top), position)

    def test_coalesce_partial_and_discard_result_cancelled_before_render(self):
        app = self.app
        with patch.dict(app.begin.__globals__, Thread=Mock()):
            self.assertTrue(app.begin(text='old', capture_seconds=0.15))
        request = app.cancel_event
        for i in range(100):
            app.queue_partial(request, str(i))
        with patch.object(app, 'update_stream') as draw:
            self.until(lambda: draw.called)
            draw.assert_called_once_with('99')
            self.assertGreaterEqual(app.first_render, 0.15)
        app.messages.put(('translation', ('Stale', 'en', 'ru', 'old', {}, None, 'normal')))
        app.stop_translation()
        self.until(lambda: not app.busy)
        self.assertNotIn('Stale', self.output())
        self.assertFalse(app.workspace_data.history())

    def test_partial_cancel_and_repeated_result_from_cache(self):
        self.app.set_source_text('An example')
        self.app.translate_text()
        self.until(lambda: self.output() == 'Начало')
        self.app.stop_translation()
        self.until(lambda: not self.app.busy)
        self.assertIn('остановлен', self.app.status.get())
        self.backend.release.set()
        self.app.translate_text()
        self.until(lambda: self.output() == 'Готовый перевод' and not self.app.busy)
        self.assertIn('слоёв на GPU: 8', self.app.status.get())
        self.app.translate_text()
        self.until(lambda: not self.app.busy)
        self.assertIn('кэш', self.app.status.get())
        self.assertEqual(len(self.backend.calls), 2)
        self.assertEqual(len(self.app.workspace_data.history()), 2)

    def test_game_capture_uses_profile_and_keeps_popup_reopenable(self):
        self.app.capture_profile = 'example.exe'
        self.app.game_profiles['example.exe'] = {'source_language': 'en', 'target_language': 'ja',
                                                  'ocr_mode': 'upscale', 'translation_style': 'subtitle'}
        self.app.workspace_data.set_glossary('example.exe', [GlossaryEntry('Quest', 'クエスト')])
        self.backend.release.set()
        modes = []
        image = Image.new('RGB', (160, 60))

        def fake_recognizer(image, source, *, mode):
            modes.append(mode)
            return SimpleNamespace(text='Quest requires 200 coins', uncertain=('200 coins',))

        self.app.recognizer = SimpleNamespace(recognize_details=fake_recognizer)
        self.app.start_screen_translation(image, (1, 1, 161, 61))
        self.until(lambda: not self.app.busy)
        self.assertEqual(modes, ['upscale'])
        self.assertEqual(self.backend.calls[0][1:3], ('en', 'ja'))
        self.assertIn('クエスト', self.backend.calls[0][3])
        self.assertIn('200', self.app.status.get())
        self.assertTrue(self.app.source.tag_ranges('ocr_uncertain'))
        self.assertEqual(self.app.workspace_data.history()[0].profile, 'example.exe')
        self.app.close_popup()
        self.app.show_previous_translation()
        self.assertEqual(self.app.popup_text, 'Готовый перевод')
        self.app.start_screen_translation(image, (1, 1, 161, 61))
        self.until(lambda: not self.app.busy)
        self.assertEqual(modes, ['upscale'])
        self.assertEqual(len(self.backend.calls), 1)

    def test_auto_capture_supersedes_an_older_translation_only_after_new_text(self):
        bounds = (1, 1, 161, 61)
        watcher = self.app.region_watcher = object()
        image = Image.new('RGB', (160, 60))
        with patch.object(self.app, 'current_capture_bounds', return_value=bounds):
            self.app.start_screen_translation(image, bounds, watched=True, recognized=('The first line', (), 0))
            self.until(lambda: self.app.active_watched_text == 'The first line' and self.backend.calls)
            self.app.accept_game_text(watcher, bounds, image, ('The first line', (), 0))
            self.assertFalse(self.app.cancel_event.is_set())
            self.app.accept_game_text(watcher, bounds, image, ('The new line', (), 0))
            self.until(lambda: len(self.backend.calls) == 2)
            self.backend.release.set()
            self.until(lambda: not self.app.busy and self.app.popup_text == 'Готовый перевод')
        self.assertEqual(self.app.editor_text(), 'The new line')

    def test_game_shortcuts_parse_and_allow_disabling_one_command(self):
        shortcut = self.app.parse_game_shortcut('Ctrl+Shift+F8')
        self.assertEqual(shortcut.label, 'Ctrl+Shift+F8')
        keys = self.app.read_overlay_keys({
            'toggle_game_mode': [shortcut.modifiers, shortcut.key], 'toggle_popup_interaction': '',
        })
        self.assertEqual(keys, {'toggle_game_mode': shortcut, 'toggle_popup_interaction': None})
        with self.assertRaises(ValueError):
            self.app.parse_game_shortcut('Ctrl+Ctrl+F8')

    def test_game_popup_is_clickable_and_dismisses_on_outside_click(self):
        self.app.game_mode.set(True)
        self.app.show_translation_popup((1, 1, 161, 61))
        popup = self.app.popup
        mask = WS_EX_TRANSPARENT | WS_EX_NOACTIVATE
        self.assertEqual(USER32.GetWindowLongW(popup.handle, GWL_EXSTYLE) & mask, WS_EX_NOACTIVATE)
        self.assertIsNotNone(popup.outside_click)
        self.app.toggle_popup_interaction()
        self.assertEqual(USER32.GetWindowLongW(popup.handle, GWL_EXSTYLE) & mask, mask)
        point = ctypes.wintypes.POINT(popup.geometry[0] + 10, popup.geometry[1] + 10)
        popup.outside_click.on_mouse(0, 0x0201, ctypes.addressof(point))
        self.root.update()
        self.assertIs(self.app.popup, popup)
        point.x = popup.geometry[0] - 5
        popup.outside_click.on_mouse(0, 0x0201, ctypes.addressof(point))
        self.until(lambda: self.app.popup is None)

    def test_overlay_hotkeys_set_click_through_and_close_the_popup(self):
        self.app.open_tools()
        self.app.game_mode.set(True)
        self.app.show_translation_popup((1, 1, 161, 61))
        identifiers = {action: identifier for identifier, (action, _) in self.app.registered_overlay_keys.items()}
        self.app.window_message(self.app.handle, 0x0312, identifiers['toggle_popup_interaction'], 0)
        self.until(lambda: not self.app.popup_interactive)
        self.assertTrue(self.app.tools_window.through.instate(['selected']))
        self.app.window_message(self.app.handle, 0x0312, identifiers['toggle_game_mode'], 0)
        self.until(lambda: self.app.popup is None)
        self.assertFalse(self.app.game_mode.get())
        self.assertTrue(self.app.tools_window.through.instate(['disabled']))
        self.app.window_message(self.app.handle, 0x0312, identifiers['toggle_popup_interaction'], 0)
        self.until(self.app.messages.empty)
        self.assertFalse(self.app.popup_interactive)
        settings = json.loads(self.app.settings_path.read_text())
        self.assertTrue(settings['popup_click_through'])
        self.assertFalse(settings['game_mode'])

    def test_overlay_shortcut_registration_rolls_back_after_conflict(self):
        current = self.app.registered_overlay_keys.copy()
        keys = {'toggle_game_mode': self.app.parse_game_shortcut('Ctrl+Shift+F8'),
                'toggle_popup_interaction': self.app.shortcut}
        native = self.app.register_overlay_keys.__globals__['USER32']
        with patch.object(self.app, 'register_hotkey', return_value=True) as register, \
                patch.object(native, 'UnregisterHotKey') as unregister:
            with self.assertRaises(ValueError):
                self.app.register_overlay_keys(keys)
            identifier, _ = register.call_args.args
            unregister.assert_called_once_with(self.app.handle, identifier)
        self.assertEqual(self.app.registered_overlay_keys, current)
        self.assertNotIn('overlay_keys', json.loads(self.app.settings_path.read_text()))

    def test_clipboard_image_and_advanced_settings_open(self):
        self.app.open_advanced_settings()
        self.root.update_idletasks()
        image = Image.new('RGB', (50, 20))
        with patch.object(self.root, 'clipboard_get', side_effect=tk.TclError), \
                patch('PIL.ImageGrab.grabclipboard', return_value=image), patch.object(self.app, 'begin') as begin:
            self.assertEqual(self.app.paste_selection(self.app.source), 'break')
            self.assertIs(begin.call_args.kwargs['image'], image)
