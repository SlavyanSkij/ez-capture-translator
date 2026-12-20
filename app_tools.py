import sqlite3
from queue import Empty, SimpleQueue
from threading import Thread
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

from PIL import Image, ImageTk

from vision import vision_available
from model_download import SMALL_MODEL
from game_capture import client_bounds, foreground_window, restore_region, window_profile
from hotkeys import ALT, CTRL, SHIFT, KEY_NAMES, Hotkey, save_settings
from languages import AUTO, TRANSLATION_LANGUAGES
from output_tools import align_lines, installed_voices, speak_text
from workspace_data import GlossaryEntry
from workspace_dialogs import open_glossary, open_history


BACKENDS = {'Авто': 'auto', 'Видеокарта': 'gpu', 'Процессор': 'cpu'}
OCR_MODES = {'Обычный': 'normal', 'Высокий контраст': 'contrast', 'Инверсия': 'invert',
             'Мелкий текст': 'upscale', 'ИИ напрямую (без OCR)': 'vision'}
STYLES = {'Естественный': 'natural', 'Ближе к оригиналу': 'literal', 'Короткий для субтитров': 'subtitle',
          'Литературный': 'literary', 'Технический': 'technical'}
RATES = {'Медленно': -4, 'Чуть медленнее': -2, 'Обычно': 0, 'Чуть быстрее': 2, 'Быстро': 4}
OVERLAY_COMMANDS = {
    'toggle_game_mode': 'Показывать перевод поверх игры',
    'toggle_popup_interaction': 'Клики проходят в игру',
}


def label_for(choices, value):
    return next((label for label, key in choices.items() if key == value), next(iter(choices)))


class AppTools:
    def save_capture_region(self):
        if not self.capture_profile or self.game_relative_bounds is None:
            return
        profile = self.game_profiles.get(self.capture_profile)
        if not isinstance(profile, dict):
            profile = self.game_profiles[self.capture_profile] = {}
        regions = profile.get('regions')
        if not isinstance(regions, dict):
            regions = profile['regions'] = {}
        regions[self.capture_slot.get()] = self.game_relative_bounds
        self.save_tool_settings({'game_profiles': self.game_profiles})

    def restore_saved_region(self, handle):
        profile_name = window_profile(handle)
        profiles = self.game_profiles.get(profile_name)
        if not isinstance(profiles, dict):
            return None
        regions = profiles.get('regions')
        if not isinstance(regions, dict):
            return None
        relative = regions.get(self.capture_slot.get())
        bounds = restore_region(relative, client_bounds(handle))
        if bounds is not None:
            self.capture_window, self.capture_profile = handle, profile_name
            self.game_relative_bounds, self.last_capture_bounds = relative, bounds
        return bounds

    def change_capture_slot(self):
        self.last_watched_text = ''
        if self.region_watcher is not None:
            self.toggle_game_watch()
        self.last_capture_bounds = self.game_relative_bounds = None
        handle = self.capture_window or foreground_window()
        if self.restore_saved_region(handle) is None:
            self.status.set(f'Область «{self.capture_slot.get()}» ещё не задана.')

    def save_current_game_profile(self):
        if not self.capture_profile:
            self.status.set('Сделай захват горячей клавишей из окна игры, чтобы выбрать профиль.')
            return
        profile = self.game_profiles.get(self.capture_profile)
        if not isinstance(profile, dict):
            profile = self.game_profiles[self.capture_profile] = {}
        profile.setdefault('popup_options', self.popup_options)
        profile.update({'source_language': self.source_language, 'target_language': self.target_language,
                        'ocr_mode': self.ocr_mode,
                        'translation_style': self.translation_style})
        if self.save_tool_settings({'game_profiles': self.game_profiles}):
            self.status.set(f'Профиль {self.capture_profile} сохранён.')

    @staticmethod
    def parse_game_shortcut(text):
        names = {name.casefold(): code for code, name in KEY_NAMES.items()}
        modifiers = {'ctrl': CTRL, 'alt': ALT, 'shift': SHIFT}
        parts = [part.strip().casefold() for part in text.split('+')]
        if (len(parts) < 2 or len(set(parts[:-1])) != len(parts[:-1]) or
                any(part not in modifiers for part in parts[:-1]) or parts[-1] not in names):
            raise ValueError(f'Некорректное сочетание «{text}». Пример: Ctrl+Alt+R.')
        return Hotkey(sum(modifiers[part] for part in parts[:-1]), names[parts[-1]])

    def edit_game_hotkeys(self, parent):
        if self.overlay_keys_window is not None:
            self.overlay_keys_window.lift()
            return
        dialog = tk.Toplevel(parent)
        self.overlay_keys_window = dialog
        dialog.attributes('-alpha', 0)
        dialog.configure(background=self.palette['background'])
        dialog.title('Горячие клавиши')
        dialog.transient(parent)
        dialog.resizable(False, False)
        dialog.bind('<Escape>', lambda _: dialog.destroy())

        def closed(event):
            if event.widget is dialog:
                self.overlay_keys_window = None

        dialog.bind('<Destroy>', closed, add='+')
        panel = ttk.Frame(dialog, padding=12)
        panel.pack(fill='both', expand=True)
        panel.columnconfigure(1, weight=1)
        fields = {}
        for row, (action, label) in enumerate(OVERLAY_COMMANDS.items()):
            shortcut = self.overlay_keys[action]
            ttk.Label(panel, text=label).grid(row=row, column=0, sticky='w', padx=(0, 12), pady=4)
            field = fields[action] = tk.StringVar(dialog, value=shortcut.label if shortcut else '')
            ttk.Entry(panel, textvariable=field).grid(row=row, column=1, sticky='ew', pady=4)
        ttk.Label(panel, text='Например, Ctrl+Alt+O. Пустое поле отключает сочетание.',
                  wraplength=390).grid(row=2, columnspan=2, sticky='w', pady=12)

        def apply():
            try:
                keys = {action: self.parse_game_shortcut(field.get()) if field.get().strip() else None
                        for action, field in fields.items()}
                self.register_overlay_keys(keys)
            except (OSError, ValueError) as error:
                messagebox.showwarning('Горячие клавиши', str(error), parent=dialog)
                return
            dialog.destroy()

        ttk.Button(panel, text='Сохранить', command=apply).grid(row=3, column=1, sticky='e')
        self.remember_dialog_position(dialog, 'game_keys')

    def game_profile_options(self):
        stored = self.game_profiles.get(self.capture_profile)
        choices = {AUTO, *TRANSLATION_LANGUAGES}
        options = {'name': self.capture_profile, 'keep_lines': self.capture_slot.get() != 'Диалог'}
        if not isinstance(stored, dict):
            return options
        for key in ('source_language', 'target_language'):
            value = stored.get(key)
            if isinstance(value, str) and value in choices:
                options[key] = value
        for key, allowed in (('ocr_mode', OCR_MODES), ('translation_style', STYLES)):
            if stored.get(key) in allowed.values():
                options[key] = stored[key]
        if isinstance(stored.get('popup_options'), dict):
            options['popup_options'] = self.parse_popup_options(stored['popup_options'])
        return options

    def save_tool_settings(self, changes):
        try:
            save_settings(self.settings_path, changes)
        except OSError as error:
            self.status.set(f'Не удалось сохранить настройки. {error}')
            return False
        return True

    def show_translation_history(self):
        dialog = open_history(self.window, self.workspace_data, palette=self.palette,
                              on_open=self.open_history_entry,
                              on_copy=lambda text: self.write_clipboard(text, 'Текст скопирован.'))
        self.remember_dialog_position(dialog, 'history')

    def open_history_entry(self, entry):
        if self.busy or self.capturing:
            return
        self.cancel_auto_translation()
        self.set_source_text(entry.source)
        self.replace(self.output, entry.translation, readonly=True)
        self.last_translation = (entry.source, entry.source_language)
        self.last_completed = entry.translation
        self.last_target = entry.target_language
        self.last_image = None
        self.update_original_button()
        self.status.set('Открыт сохранённый перевод.')

    def show_game_glossary(self):
        dialog = open_glossary(self.window, self.workspace_data, palette=self.palette,
                               profile=self.capture_profile)
        self.remember_dialog_position(dialog, 'glossary')

    def remember_term(self, *, initial_translation=''):
        source = self.selected_text(self.source)
        if not source:
            source = simpledialog.askstring('Глоссарий', 'Термин в оригинале', parent=self.window)
        if not source:
            return
        translation = simpledialog.askstring('Глоссарий', f'Перевод термина «{source}»',
                                             initialvalue=initial_translation or self.selected_text(self.output),
                                             parent=self.window)
        if not translation:
            return
        try:
            entries = {item.source.casefold(): item for item in self.workspace_data.glossary(self.capture_profile)}
            entries[source.strip().casefold()] = GlossaryEntry(source.strip(), translation.strip())
            self.workspace_data.set_glossary(self.capture_profile, list(entries.values()))
        except (OSError, sqlite3.Error, ValueError) as error:
            self.status.set(f'Не удалось сохранить термин. {error}')
        else:
            self.status.set('Термин сохранён в глоссарии.')

    @staticmethod
    def selected_text(widget):
        return widget.get('sel.first', 'sel.last').strip() if widget.tag_ranges('sel') else ''

    def translate_alternatives(self):
        source = self.selected_text(self.source) or self.editor_text()
        if source and not self.busy:
            self.close_popup()
            self.begin(text=source, alternative=True)
        elif not source:
            self.status.set('Введи или выдели фразу в поле оригинала.')
        else:
            self.status.set('Дождись завершения текущего перевода.')

    def show_alternatives(self, source, result):
        dialog = self.tool_window('Варианты перевода', '570x300', 'alternatives')
        panel = ttk.Frame(dialog, padding=12)
        panel.pack(fill='both', expand=True)
        ttk.Label(panel, text=source, wraplength=525).pack(anchor='w', pady=(0, 10))
        self.tool_text(panel, result, height=8).pack(fill='both', expand=True)
        ttk.Button(panel, text='Копировать', command=lambda: self.write_clipboard(
            result, 'Варианты скопированы.')).pack(anchor='e', pady=(10, 0))

    def load_speech_settings(self, settings):
        voice = settings.get('speech_voice')
        rate = settings.get('speech_rate')
        self.speech_voice = voice if isinstance(voice, str) and len(voice) <= 256 else ''
        self.speech_rate = rate if type(rate) is int and rate in RATES.values() else 0
        self.speech_process = None

    def stop_speech(self):
        process = getattr(self, 'speech_process', None)
        if process and process.poll() is None:
            process.terminate()
        self.speech_process = None

    def speak_translation(self, text=None):
        if self.speech_process and self.speech_process.poll() is None:
            self.stop_speech()
            self.status.set('Озвучка остановлена.')
            return
        text = text or self.selected_text(self.output) or self.output.get('1.0', 'end-1c').strip()
        if text:
            try:
                self.speech_process = speak_text(text, self.last_target or self.target_language,
                                                 voice=self.speech_voice, rate=self.speech_rate)
                self.status.set('Для остановки нажми «Озвучить» ещё раз.')
                self.check_speech(self.speech_process)
            except OSError as error:
                self.status.set(f'Не удалось запустить озвучку. {error}')
        else:
            self.status.set('Сначала переведи текст, чтобы прослушать его.')

    def check_speech(self, process):
        if self.speech_process is not process:
            return
        code = process.poll()
        if code is None:
            self.window.after(250, self.check_speech, process)
            return
        self.speech_process = None
        if code != 0:
            self.status.set('Озвучка не сработала. Проверь, установлен ли голос Windows для этого языка.')
        elif self.status.get() == 'Для остановки нажми «Озвучить» ещё раз.':
            self.status.set('Озвучка завершена.')

    def compare_translation(self):
        if self.last_image is None:
            self.status.set('Сделай захват экрана или открой изображение для сравнения.')
            return
        dialog = self.tool_window('Оригинал и перевод', '820x430', 'compare_image')
        frame = ttk.Frame(dialog, padding=12)
        frame.pack(fill='both', expand=True)
        image = self.last_image.copy()
        image.thumbnail((380, 390), Image.Resampling.LANCZOS)
        photo = ImageTk.PhotoImage(image)
        preview = ttk.Label(frame, image=photo)
        preview.photo = photo
        preview.pack(side='left', padx=(0, 12))
        output = self.tool_text(frame, self.output.get('1.0', 'end-1c'))
        output.pack(side='right', fill='both', expand=True)

    def compare_lines(self):
        if not self.output.get('1.0', 'end-1c').strip():
            self.status.set('Сначала переведи текст, чтобы сравнить строки.')
            return
        pairs = align_lines(self.editor_text(), self.output.get('1.0', 'end-1c'))
        if not pairs:
            return
        dialog = self.tool_window('Сравнение строк', '780x480', 'compare_lines')
        frame = ttk.Frame(dialog, padding=12)
        frame.pack(fill='both', expand=True)
        table = ttk.Treeview(frame, columns=('source', 'translation'), show='headings', selectmode='browse')
        table.heading('source', text='Оригинал')
        table.heading('translation', text='Перевод')
        scroll = ttk.Scrollbar(frame, command=table.yview)
        scroll.pack(side='right', fill='y')
        table.configure(yscrollcommand=scroll.set)
        table.pack(fill='both', expand=True)
        detail = self.tool_text(frame, '', height=7)
        detail.pack(fill='x', pady=(8, 0))
        for index, (source, translation) in enumerate(pairs):
            table.insert('', 'end', iid=str(index), values=(source.replace('\n', ' '), translation.replace('\n', ' ')))
        def display(_event):
            if table.selection():
                source, translation = pairs[int(table.selection()[0])]
                self.replace(detail, f'{source}\n\n{translation}', readonly=True)
        table.bind('<<TreeviewSelect>>', display)
        def highlight(event):
            row = table.identify_row(event.y)
            if row and table.selection() != (row,):
                table.selection_set(row)
        table.bind('<Motion>', highlight)
        table.selection_set('0')

    def tool_window(self, title, size, position_key, *, parent=None):
        owner = parent if parent is not None else self.window
        dialog = tk.Toplevel(owner)
        dialog.title(title)
        dialog.transient(owner)
        if size:
            dialog.geometry(size)
        dialog.configure(background=self.palette['background'])
        if size:
            self.remember_dialog_position(dialog, position_key)
        else:
            dialog.attributes('-alpha', 0)
        if parent is not None:
            def restore_grab(event):
                if event.widget is dialog and parent.winfo_exists():
                    parent.grab_set()
            dialog.bind('<Destroy>', restore_grab, add='+')
            dialog.grab_set()
        return dialog

    def tool_text(self, parent, text, **kwargs):
        field = tk.Text(parent, wrap='word', background=self.palette['surface'],
                        foreground=self.palette['text'], **kwargs)
        self.replace(field, text, readonly=True)
        self.bind_clipboard(field, allow_paste=False)
        return field

    def option_snapshot(self):
        return {key: getattr(self, key) for key in ('backend_mode', 'gpu_layers', 'detailed_timing',
                'cpu_threads', 'ocr_mode', 'translation_style', 'store_history', 'popup_options',
                'speech_rate', 'speech_voice')}

    def apply_tool_options(self, data):
        if self.resources_busy() or self.capturing:
            raise ValueError('Дождись завершения перевода, захвата или скачивания модели.')
        options = self.option_snapshot()
        if type(data.get('speech_rate')) is int and data['speech_rate'] in RATES.values():
            options['speech_rate'] = data['speech_rate']
        if isinstance(data.get('speech_voice'), str) and len(data['speech_voice']) <= 256:
            options['speech_voice'] = data['speech_voice']
        for name, choices in (('backend_mode', BACKENDS), ('ocr_mode', OCR_MODES), ('translation_style', STYLES)):
            if data.get(name) in choices.values():
                options[name] = data[name]
        for name in ('detailed_timing', 'store_history'):
            if type(data.get(name)) is bool:
                options[name] = data[name]
        if 'gpu_layers' in data:
            val = data['gpu_layers']
            if val is not None and (type(val) is not int or not 1 <= val <= 99):
                raise ValueError('Укажи от 1 до 99 слоёв GPU или оставь поле пустым.')
            options['gpu_layers'] = val
        if 'cpu_threads' in data:
            val = data['cpu_threads']
            if val is not None and (type(val) is not int or not 1 <= val <= 128):
                raise ValueError('Укажи от 1 до 128 потоков CPU или оставь поле пустым.')
            options['cpu_threads'] = val
        if 'popup_options' in data:
            options['popup_options'] = self.parse_popup_options(data['popup_options'])
        if data.get('ocr_mode') == 'vision' and not vision_available(self.engine_folder, self.model_id == SMALL_MODEL):
            raise ValueError('Скачай подходящий модуль в «Модели перевода» или выбери обычное распознавание.')
        if any(options[k] != getattr(self, k) for k in ('backend_mode', 'gpu_layers', 'cpu_threads')):
            options['performance_profile'] = 'custom'
        if not self.save_tool_settings(options):
            raise OSError('Не удалось записать файл настроек.')
        if (self.backend_mode, self.gpu_layers, self.cpu_threads) != (
                options['backend_mode'], options['gpu_layers'], options['cpu_threads']):
            self.translator.close()
            self.profile = 'custom'
            self.backend_mode, self.gpu_layers = options['backend_mode'], options['gpu_layers']
            self.cpu_threads = options['cpu_threads']
            self.translator = self.new_engine()
        self.close_popup()
        for key, value in options.items():
            setattr(self, key, value)
        self.status.set('Настройки переводчика сохранены.')

    def finish_option_window(self, dialog, key):
        dialog.resizable(False, False)
        dialog.bind('<Escape>', lambda _: dialog.destroy())
        self.remember_dialog_position(dialog, key)

    def open_advanced_settings(self, *, parent=None):
        if self.busy or self.model_downloading:
            message = 'Дождись завершения текущего перевода или скачивания модели.'
            if parent is not None:
                messagebox.showinfo('Дополнительные настройки', message, parent=parent)
            else:
                self.status.set(message)
            return
        dialog = self.tool_window('Дополнительные настройки', None, 'advanced_settings', parent=parent)
        panel = ttk.Frame(dialog, padding=16)
        panel.pack(fill='both', expand=True)
        panel.columnconfigure(1, weight=1)
        variables = {}
        voices = {'Авто по языку': ''}
        if self.speech_voice:
            voices[self.speech_voice] = self.speech_voice
        for index, (key, title, choices, current, hint) in enumerate((
            ('ocr_mode', 'Чтение с картинки', OCR_MODES, self.ocr_mode,
             'Для прямого перевода выбери язык назначения. ИИ выдаёт только перевод, без текста оригинала.'
             if vision_available(self.engine_folder, self.model_id == SMALL_MODEL) else 'Для прямого перевода нужен модуль mmproj Q8_0.'),
            ('translation_style', 'Стиль перевода', STYLES, self.translation_style,
             'Для инструкций подойдёт технический стиль, для рассказов — литературный.'),
            ('speech_rate', 'Скорость речи', RATES, self.speech_rate, ''),
            ('speech_voice', 'Голос Windows', voices, self.speech_voice,
             'Для других языков голос выбирается автоматически из установленных на ПК.'),
        )):
            row = index * 2
            ttk.Label(panel, text=title).grid(row=row, column=0, sticky='w', padx=(0, 12), pady=3)
            var = tk.StringVar(value=label_for(choices, current))
            picker = ttk.Combobox(panel, state='readonly', values=tuple(choices), textvariable=var, width=34)
            picker.grid(row=row, column=1, sticky='ew', pady=3)
            if hint:
                ttk.Label(panel, text=hint, wraplength=460).grid(
                    row=row + 1, columnspan=2, sticky='w', pady=(0, 9))
            variables[key] = (var, choices)
        ttk.Label(panel, wraplength=460, text=(
            'OCR — базовая модель для китайского и латиницы, отдельные модели для кириллицы, '
            'арабской письменности, деванагари и корейского. Перевод текста поддерживает больше языков.'
        )).grid(row=8, columnspan=2, sticky='w', pady=4)
        voice_picker = picker
        results = SimpleQueue()

        def update_voices():
            nonlocal voice_job
            voice_job = None
            try:
                names = results.get_nowait()
            except Empty:
                voice_job = dialog.after(150, update_voices)
                return
            voices.update((name, name) for name in names)
            voice_picker.configure(values=tuple(voices))

        Thread(target=lambda: results.put(installed_voices()), daemon=True).start()
        voice_job = dialog.after(150, update_voices)
        def cancel_lookup(event):
            if event.widget is dialog and voice_job is not None:
                dialog.after_cancel(voice_job)
        dialog.bind('<Destroy>', cancel_lookup, add='+')
        timing = tk.BooleanVar(value=self.detailed_timing)
        ttk.Checkbutton(panel, text='Показывать время перевода и устройство', variable=timing).grid(
            row=10, columnspan=2, sticky='w', pady=(8, 2))

        def apply():
            try:
                data = {key: choices[var.get()] for key, (var, choices) in variables.items()}
                data['detailed_timing'] = timing.get()
                self.apply_tool_options(data)
            except (OSError, ValueError, KeyError, TypeError) as error:
                messagebox.showwarning('Настройки', str(error), parent=dialog)
            else:
                dialog.destroy()
        ttk.Button(panel, text='Производительность…', command=lambda: self.open_performance(dialog)).grid(
            row=11, column=0, sticky='w', pady=(12, 0))
        ttk.Button(panel, text='Сохранить', style='Accent.TButton', command=apply).grid(
            row=11, column=1, sticky='e', pady=(12, 0))
        self.finish_option_window(dialog, 'advanced_settings')
