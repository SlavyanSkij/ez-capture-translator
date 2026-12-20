"""Local model management. Only the Tk thread changes settings and widgets."""

from http.client import HTTPException
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event, Thread
from time import monotonic
import tkinter as tk
from tkinter import messagebox, ttk

from model_download import (MODELS, SMALL_MODEL, SMALL_VISION_ID, VISION_ID, download_model,
                            find_model, model_file, verify_model)


def display_size(size):
    if size < 1_000_000_000:
        return f'{size / 1e6:.0f} МБ'
    return f'{size / 1e9:.2f} ГБ'.replace('.', ',')


def open_model_manager(app, parent):
    dialog = app.tool_window('Модели перевода', None, 'model_manager', parent=parent)
    ModelManager(app, dialog)
    app.finish_option_window(dialog, 'model_manager')
    return dialog


class ModelManager:
    def __init__(self, app, dialog):
        self.app, self.dialog = app, dialog
        self.folder = Path(app.translator.folder)
        self.ids = (*MODELS, VISION_ID, SMALL_VISION_ID)
        self.cancelled = None
        self.poll_job = None
        self.messages = SimpleQueue()
        panel = ttk.Frame(dialog, padding=16)
        panel.pack(fill='both', expand=True)
        self.active = ttk.Label(panel)
        self.active.pack(anchor='w', pady=(0, 8))
        self.picker = ttk.Combobox(panel, state='readonly', width=48, values=[
            f'{model_file(key).title} · {display_size(model_file(key).size)}' for key in self.ids
        ])
        self.picker.current(self.ids.index(app.model_id))
        self.picker.bind('<<ComboboxSelected>>', lambda _: self.refresh())
        self.picker.pack(fill='x')
        self.details = ttk.Label(panel, wraplength=440)
        self.details.pack(anchor='w', pady=(8, 6))
        self.progress = ttk.Progressbar(panel)
        self.progress.pack(fill='x')
        self.status = ttk.Label(panel, wraplength=440)
        self.status.pack(anchor='w', pady=(5, 12))
        actions = ttk.Frame(panel)
        actions.pack(fill='x')
        self.install = ttk.Button(actions, command=self.download)
        self.verify = ttk.Button(actions, text='Проверить', command=lambda: self.start('verify'))
        self.activate = ttk.Button(actions, text='Выбрать', command=lambda: self.start('activate'),
                                   style='Accent.TButton')
        self.remove = ttk.Button(actions, text='Удалить…', command=self.delete)
        for button in (self.install, self.verify, self.activate, self.remove):
            button.pack(side='left', padx=(0, 5))
        self.cancel = ttk.Button(panel, text='Отменить', command=self.stop)
        self.cancel.pack(side='left', pady=(12, 0))
        ttk.Button(panel, text='Закрыть', command=dialog.destroy).pack(side='right', pady=(12, 0))
        dialog.bind('<Destroy>', self.on_destroy, add='+')
        self.refresh()
        self.picker.focus_set()

    @property
    def selection(self):
        return self.ids[self.picker.current()]

    def protected(self, key):
        if self.app.model_downloading or self.app.busy or self.app.capturing or getattr(self.app, 'warming', False):
            return True
        if key in (VISION_ID, SMALL_VISION_ID):
            if (self.app.model_id == SMALL_MODEL) != (key == SMALL_VISION_ID):
                return False
            return self.app.ocr_mode == 'vision' or self.app.translator.vision_loaded
        return key == self.app.model_id

    def refresh(self, message=''):
        key = self.selection
        spec = model_file(key)
        path = find_model(self.folder, key)
        partial = self.folder / (spec.filename + '.part')
        self.active.configure(text=f'Index-Translate · {MODELS[self.app.model_id].title}')
        self.picker.configure(state='readonly')
        self.progress.configure(value=0)
        self.cancel.configure(state='disabled')
        self.install.configure(text='Продолжить' if partial.is_file() else 'Скачать',
                               state='disabled' if path or self.app.model_downloading else 'normal')
        self.verify.configure(state='normal' if path else 'disabled')
        can_select = path and key in MODELS and (key != self.app.model_id or self.app.needs_model)
        self.activate.configure(state='normal' if can_select else 'disabled')
        self.remove.configure(state='disabled' if not path or self.protected(key) else 'normal')
        if key in (VISION_ID, SMALL_VISION_ID):
            hint = ('Для «ИИ напрямую» выбери язык перевода. Распознанный текст не выводится. '
                    'Для удаления переключись на OCR и выгрузи модель.')
        else:
            hint = ('Для 2B и 9B нужны разные модули изображений. Меньший файл экономит место, '
                    'но может снизить точность. Удалить можно только неактивную модель.')
        self.details.configure(text=hint)
        self.status.configure(text=message or ('Файл установлен' if path else 'Файл не установлен'))

    def download(self):
        spec = model_file(self.selection)
        if messagebox.askyesno('Загрузка с Hugging Face',
                               f'Скачать «{spec.title}»? Размер файла {display_size(spec.size)}. '
                               'После отмены можно продолжить загрузку.', parent=self.dialog):
            self.start('download')

    def delete(self):
        key = self.selection
        path = find_model(self.folder, key)
        if path and not self.protected(key) and messagebox.askyesno(
                'Удалить файл', f'Удалить {path.name} с диска без возможности восстановления?',
                parent=self.dialog, default=messagebox.NO):
            try:
                if self.protected(key) or self.cancelled is not None:
                    return
                path.unlink()
                self.refresh('Файл удалён.')
            except OSError as error:
                self.refresh(f'Не удалось удалить файл. {error}')

    def stop(self):
        if self.cancelled is not None:
            self.cancelled.set()
            self.cancel.configure(state='disabled')
            self.status.configure(text='Отменяю…')

    def on_destroy(self, event):
        if event.widget is self.dialog:
            if self.cancelled is not None:
                self.cancelled.set()
            if self.poll_job is not None:
                self.dialog.after_cancel(self.poll_job)

    def start(self, action):
        if self.cancelled is not None:
            return
        key = self.selection
        self.cancelled = Event()
        for widget in (self.picker, self.install, self.verify, self.activate, self.remove):
            widget.configure(state='disabled')
        self.cancel.configure(state='normal')
        self.status.configure(text='Подключаюсь…' if action == 'download' else 'Проверяю SHA-256…')
        self.progress.configure(maximum=model_file(key).size, value=0)
        Thread(target=transfer, args=(self.folder, key, action, self.cancelled, self.messages),
               daemon=True).start()
        self.poll_job = self.dialog.after(100, self.poll)

    def poll(self):
        self.poll_job = None
        while True:
            try:
                kind, value = self.messages.get_nowait()
            except Empty:
                self.poll_job = self.dialog.after(100, self.poll)
                return
            if kind == 'done':
                action, key, path, message = value
                cancelled = self.cancelled.is_set()
                self.cancelled = None
                if cancelled or (path is None and not message):
                    message = 'Загрузка приостановлена.' if action == 'download' else 'Проверка отменена.'
                elif path is not None:
                    message = 'Файл проверен. SHA-256 совпадает.'
                    if action == 'activate' or (key == self.app.model_id and self.app.needs_model):
                        try:
                            self.app.activate_model(key)
                            message = 'Модель выбрана.'
                        except (OSError, RuntimeError, ValueError) as error:
                            message = str(error)
                self.refresh(message)
                return
            if not self.cancelled.is_set():
                self.progress.configure(value=value)
                percent = value * 100 // model_file(self.selection).size
                self.status.configure(text=f'{kind} · {percent}%')


def transfer(folder, key, action, cancelled, messages):
    last = 0

    def update(stage, value):
        nonlocal last
        now = monotonic()
        if now - last >= 0.1 or value == model_file(key).size:
            last = now
            messages.put((stage, value))

    def checking(value):
        update('Проверяю SHA-256', value)

    path, message = None, ''
    try:
        if action == 'download':
            path = download_model(folder, lambda value: update('Скачиваю', value), cancelled,
                                  model_id=key, verify_progress=checking)
        else:
            path = verify_model(folder, key, cancelled, checking)
    except (OSError, RuntimeError, HTTPException, ValueError) as error:
        message = str(error)
    messages.put(('done', (action, key, path, message)))
