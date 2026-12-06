import ctypes
from ctypes import wintypes
from http.client import HTTPException
from pathlib import Path
from queue import Empty, Queue
import sys
from threading import Event, Thread
from time import monotonic
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import webbrowser

from PIL import Image, ImageDraw, ImageGrab, ImageTk

from capture_popup import POPUP_OUTSIDE_CLICK, CapturePopup, OutsideClick
from copy_shortcut import CopyShortcut, USER32 as COPY_USER32, VK_C
from engine import load_image, Recognizer, Translator
from hotkeys import (ALT, CTRL, SHIFT, DEFAULT_HOTKEY, Hotkey, load_preferences,
                     load_source_language, read_settings, save_preferences, save_settings,
                     save_source_language)
from languages import AUTO, TRANSLATION_LANGUAGES, detect_language, resolve_target
from model_download import MODEL_BYTES, download_model, find_model
from release_notes import RELEASES, VERSION
from tray import EXIT, NOTIFICATION_CLICK, OPEN, TrayIcon
from update_check import CHECK_INTERVAL_MS, check_for_update, release_url


ROOT = Path(__file__).resolve().parent
APP_NAME = 'EZ Capture Translator'
TARGET_OPTIONS = {code: info[0] for code, info in TRANSLATION_LANGUAGES.items()}
LANGUAGE_OPTIONS = {AUTO: 'Определять автоматически', **TARGET_OPTIONS}
TARGET_CHOICES = {AUTO: 'Русский ↔ английский', **TARGET_OPTIONS}
APP_ICON = ROOT / 'EZ Capture Translator.ico'
USER32 = ctypes.WinDLL('user32', use_last_error=True)
DWM = ctypes.WinDLL('dwmapi')
DWM.DwmSetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
USER32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
USER32.SetWindowLongPtrW.restype = ctypes.c_void_p
USER32.CallWindowProcW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
USER32.CallWindowProcW.restype = ctypes.c_ssize_t
USER32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
USER32.GetAncestor.restype = wintypes.HWND
USER32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                               ctypes.c_int, ctypes.c_int, wintypes.UINT]
USER32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
USER32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
USER32.GetKeyState.argtypes = [ctypes.c_int]
USER32.GetKeyState.restype = ctypes.c_short
WM_HOTKEY = 0x0312
HOTKEY_ID = 1
STANDARD_COPY = Hotkey(CTRL, VK_C)
PALETTES = {
    'light': dict(background='#f3f5f8', text='#192939', surface='#ffffff', border='#c6d0dc',
                  control='#e8edf3', hover='#d7e3f2', muted='#566678', accent='#195dc4', pressed='#13499c'),
    'dark': dict(background='#161e29', text='#e6edf7', surface='#202b3a', border='#43536b',
                 control='#29374a', hover='#3a4b63', muted='#a7b6c8', accent='#2468c9', pressed='#2357a1'),
}


def selection_box(start, end, size):
    x1, x2 = sorted((start[0], end[0]))
    y1, y2 = sorted((start[1], end[1]))
    return max(0, x1), max(0, y1), min(size[0], x2), min(size[1], y2)


class Selection:
    def __init__(self, master, screen, origin, complete):
        self.screen = screen
        self.origin = origin
        self.complete = complete
        self.start = None
        self.window = tk.Toplevel(master)
        self.window.overrideredirect(True)
        self.window.attributes('-topmost', True)
        width, height = screen.size
        self.window.geometry(f'{width}x{height}+0+0')
        self.canvas = tk.Canvas(self.window, cursor='crosshair', borderwidth=0, highlightthickness=0)
        self.canvas.pack(fill='both', expand=True)
        self.preview = ImageTk.PhotoImage(screen, master=self.window)
        self.canvas.create_image(0, 0, image=self.preview, anchor='nw')
        self.canvas.create_rectangle(18, 18, 382, 56, fill='#111c29', outline='')
        self.canvas.create_text(32, 37, text='Выдели текст мышью   ·   Esc — отмена', anchor='w',
                                fill='#ffffff', font=('Segoe UI', 12))
        self.rectangle = self.canvas.create_rectangle(0, 0, 0, 0, outline='#68e7ff', width=3)
        self.window.bind('<Escape>', lambda _: self.finish(None))
        self.canvas.bind('<ButtonPress-1>', self.press)
        self.canvas.bind('<B1-Motion>', self.drag)
        self.canvas.bind('<ButtonRelease-1>', self.release)
        self.window.update_idletasks()
        handle = USER32.GetAncestor(self.window.winfo_id(), 2)
        USER32.SetWindowPos(handle, wintypes.HWND(-1), *origin, width, height, 0x0040)
        self.window.focus_force()

    def press(self, event):
        self.start = event.x, event.y
        self.canvas.coords(self.rectangle, *self.start, *self.start)

    def drag(self, event):
        if self.start:
            self.canvas.coords(self.rectangle, *self.start, event.x, event.y)

    def release(self, event):
        if self.start is None:
            return
        x1, y1, x2, y2 = selection_box(self.start, (event.x, event.y), self.screen.size)
        if x2 - x1 >= 5 and y2 - y1 >= 5:
            left, top = self.origin
            bounds = (left + x1, top + y1, left + x2, top + y2)
            self.finish(self.screen.crop((x1, y1, x2, y2)), bounds)
        else:
            self.start = None
            self.canvas.coords(self.rectangle, 0, 0, 0, 0)

    def finish(self, image, bounds=None):
        self.window.destroy()
        self.complete(image, bounds)


class ScreenTranslator:
    def __init__(self, window, settings_path=ROOT / 'settings.json', *, preload=True, start_in_tray=False):
        if start_in_tray:
            window.withdraw()
        self.window = window
        self.translator = Translator(ROOT)
        self.needs_model = preload and find_model(self.translator.folder) is None
        self.model_downloading = False
        self.recognizer = None
        self.preload_done = Event()
        self.messages = Queue()
        self.busy = False
        self.capturing = False
        self.capture_job = None
        self.selection = None
        self.popup = None
        self.settings_path = settings_path
        self.shortcut, self.theme = load_preferences(settings_path)
        if self.shortcut == STANDARD_COPY:
            self.shortcut = DEFAULT_HOTKEY
        self.source_language = load_source_language(settings_path)
        settings = read_settings(settings_path)
        target = settings.get('target_language')
        self.target_language = target if isinstance(target, str) and target in TARGET_CHOICES else AUTO
        self.last_translation = None
        self.notes_window = None
        self.notes_outside_click = None
        self.notes_unread = settings.get('seen_version') != VERSION
        self.update_notifications = settings.get('update_notifications') is not False
        self.seen_update = settings.get('seen_online_update')
        self.announced_update = settings.get('announced_online_update')
        self.available_update = None
        self.update_job = None
        self.update_generation = 0
        self.auto_translate = settings.get('auto_translate') is not False
        self.auto_job = None
        self.typed_request = None
        self.translate_when_ready = False
        self.settings_window = None
        self.hotkey_id = HOTKEY_ID
        self.hotkey = False
        self.status = tk.StringVar()
        window.title(APP_NAME)
        window.iconbitmap(default=str(APP_ICON))
        window.geometry('940x520')
        window.minsize(630, 400)
        window.protocol('WM_DELETE_WINDOW', self.hide_to_tray)
        self.style = ttk.Style(window)
        self.style.theme_use('clam')
        self.build()
        window.bind('<Configure>', self.layout_release_notes, add='+')
        window.bind('<ButtonPress>', self.dismiss_notes_on_click, add='+')
        window.bind('<Escape>', lambda _: self.close_release_notes(), add='+')
        window.update_idletasks()
        self.apply_theme()
        self.pending_capture = False
        self.handle = USER32.GetAncestor(window.winfo_id(), 2)
        self.tray = TrayIcon(self.handle, APP_NAME, APP_ICON)
        self.tray_maximized = False
        self.tray_retry_job = None
        self.new_window_proc = WNDPROC(self.window_message)
        pointer = ctypes.cast(self.new_window_proc, ctypes.c_void_p)
        self.old_window_proc = USER32.SetWindowLongPtrW(self.handle, -4, pointer)
        self.copy_shortcut = CopyShortcut(
            lambda foreground, sequence, point: self.messages.put(('double-copy', (foreground, sequence, point)))
        )
        self.clipboard_job = None
        self.hotkey = self.register_hotkey(self.hotkey_id, self.shortcut)
        hotkey_error = ctypes.get_last_error()
        if self.hotkey:
            self.status.set(f'Подготавливаю перевод… · {self.shortcut.label}' if preload else
                            f'Готов к захвату · {self.shortcut.label}')
        else:
            self.status.set(self.hotkey_error(self.shortcut, hotkey_error))
        self.poll_job = window.after(25, self.poll)
        if self.update_notifications:
            self.update_job = window.after(3000, self.start_update_check)
        if start_in_tray:
            self.register_startup_tray_icon()
        if self.needs_model:
            self.window.after_idle(self.start_model_download)
        elif preload:
            Thread(target=self.prepare_translation, daemon=True).start()
        else:
            self.preload_done.set()

    def apply_theme(self):
        palette = PALETTES[self.theme]
        bg, fg, surface, border = (palette[key] for key in ('background', 'text', 'surface', 'border'))
        control, hover, muted, accent = (palette[key] for key in ('control', 'hover', 'muted', 'accent'))
        self.window.configure(background=bg)
        self.theme_titlebar(self.window)
        if self.settings_window is not None:
            self.settings_window.configure(background=bg)
            self.theme_titlebar(self.settings_window)
        self.style.configure('TFrame', background=bg)
        self.style.configure('TLabel', background=bg, foreground=fg, font=('Segoe UI', 10))
        self.style.configure('Title.TLabel', font=('Segoe UI Semibold', 22))
        self.style.configure('TButton', background=control, foreground=fg, bordercolor=border,
                             lightcolor=control, darkcolor=control, focuscolor=accent,
                             font=('Segoe UI', 10), padding=(12, 8))
        self.style.map('TButton', background=[('active', hover)], foreground=[('disabled', muted)])
        self.style.configure('Accent.TButton', background=accent, foreground='white',
                             bordercolor=accent, lightcolor=accent, darkcolor=accent, focuscolor='white')
        self.style.map('Accent.TButton', background=[('disabled', control), ('active', palette['pressed'])],
                       foreground=[('disabled', muted)])
        self.style.configure('TEntry', fieldbackground=surface, foreground=fg, bordercolor=border,
                             lightcolor=surface, darkcolor=surface, selectbackground=accent, selectforeground='white')
        self.style.map('TEntry', fieldbackground=[('readonly', surface)], bordercolor=[('focus', accent)])
        self.style.configure('TCombobox', fieldbackground=surface, foreground=fg, bordercolor=border,
                             background=control, arrowcolor=fg, lightcolor=surface, darkcolor=surface)
        self.style.map('TCombobox', fieldbackground=[('readonly', surface)], foreground=[('readonly', fg)])
        for picker in (self.language_picker, self.target_picker):
            popdown = self.window.tk.call('ttk::combobox::PopdownWindow', str(picker))
            self.window.tk.call(f'{popdown}.f.l', 'configure', '-background', surface,
                                '-foreground', fg, '-selectbackground', accent, '-selectforeground', 'white')
        self.style.configure('TCheckbutton', background=bg, foreground=fg, indicatorbackground=surface,
                             bordercolor=border, focuscolor=accent, font=('Segoe UI', 10))
        self.style.map('TCheckbutton', background=[('active', hover)])
        self.style.configure('TRadiobutton', background=bg, foreground=fg, indicatorbackground=surface,
                             indicatorforeground=accent, bordercolor=border, focuscolor=accent, font=('Segoe UI', 10))
        self.style.map('TRadiobutton', background=[('active', hover)],
                       indicatorbackground=[('selected', accent), ('!selected', surface)],
                       indicatorforeground=[('selected', 'white')])
        self.style.configure('Vertical.TScrollbar', background=control, troughcolor=surface,
                             bordercolor=surface, lightcolor=control, darkcolor=control, arrowcolor=fg)
        self.style.map('Vertical.TScrollbar', background=[('active', hover)])
        for editor in (self.source, self.output):
            editor.configure(background=surface, foreground=fg, insertbackground=fg,
                             selectbackground=accent, selectforeground='white',
                             highlightbackground=border, highlightcolor=accent)
        self.source_hint.configure(background=surface, foreground=muted)
        self.update_bell()
        if self.notes_window is not None:
            self.notes_window.configure(background=border)
            self.notes_text.configure(background=surface, foreground=fg,
                                      selectbackground=accent, selectforeground='white')

    def theme_titlebar(self, window):
        handle = USER32.GetAncestor(window.winfo_id(), 2)
        dark = wintypes.BOOL(self.theme == 'dark')
        DWM.DwmSetWindowAttribute(handle, 20, ctypes.byref(dark), ctypes.sizeof(dark))

    def build(self):
        body = ttk.Frame(self.window, padding=(22, 16))
        body.pack(fill='both', expand=True)
        body.columnconfigure((0, 2), weight=1, uniform='editor')
        body.rowconfigure(3, weight=1)
        ttk.Label(body, text=APP_NAME, style='Title.TLabel').grid(row=0, column=0, sticky='w')
        ttk.Label(body, text='Офлайн').grid(row=0, column=2, sticky='e')
        toolbar = ttk.Frame(body)
        toolbar.grid(row=1, column=0, columnspan=3, sticky='w', pady=(13, 16))
        self.capture_button = ttk.Button(toolbar, text='Выделить область', style='Accent.TButton', command=self.capture)
        self.capture_button.pack(side='left', padx=(0, 8))
        self.file_button = ttk.Button(toolbar, text='Открыть картинку', command=self.open_image)
        self.file_button.pack(side='left')
        ttk.Button(toolbar, text='Настройки', command=self.open_settings).pack(side='left', padx=(8, 0))
        self.model_button = ttk.Button(toolbar, text='Загрузка модели…', command=self.start_model_download,
                                       state='disabled')
        if self.needs_model:
            self.model_button.pack(side='left', padx=(8, 0))
        source_header = ttk.Frame(body)
        source_header.grid(row=2, column=0, sticky='w', pady=(0, 5))
        ttk.Label(source_header, text='Язык оригинала').pack(side='left', padx=(0, 8))
        self.language_picker = ttk.Combobox(source_header, values=tuple(LANGUAGE_OPTIONS.values()),
                                            state='readonly', width=25)
        self.language_picker.current(tuple(LANGUAGE_OPTIONS).index(self.source_language))
        self.language_picker.pack(side='left')
        self.language_picker.bind('<<ComboboxSelected>>', self.select_source_language)
        self.style.configure('Icon.TButton', padding=(4, 2), font=('Segoe UI Symbol', 12))
        self.swap_button = ttk.Button(body, text='⇄', style='Icon.TButton', width=3, command=self.swap_translation)
        self.swap_button.grid(row=2, column=1, padx=2, pady=(0, 5))
        target_header = ttk.Frame(body)
        target_header.grid(row=2, column=2, sticky='w', pady=(0, 5))
        ttk.Label(target_header, text='Перевод на').pack(side='left', padx=(0, 8))
        self.target_picker = ttk.Combobox(target_header, values=tuple(TARGET_CHOICES.values()),
                                         state='readonly', width=23)
        self.target_picker.current(tuple(TARGET_CHOICES).index(self.target_language))
        self.target_picker.pack(side='left')
        self.target_picker.bind('<<ComboboxSelected>>', self.select_target_language)
        self.source = self.editor(body, 0)
        self.source_hint = tk.Label(
            self.source, text='Выдели текст и быстро нажми Ctrl+C+C', font=('Segoe UI', 11),
            anchor='w', justify='left', borderwidth=0, padx=0, pady=0, cursor='xterm',
        )
        self.source_hint.bind('<Button-1>', lambda _: self.source.focus_set())
        self.source.bind('<Configure>', self.resize_source_hint)
        self.source.bind('<<Modified>>', self.source_changed)
        for key in ('Return', 'KP_Enter'):
            self.source.bind(f'<{key}>', self.translate_on_enter)
            self.source.bind(f'<Shift-{key}>', self.insert_source_newline)
        self.source_hint.place(x=13, y=12)
        self.output = self.editor(body, 2)
        self.output.configure(state='disabled')
        self.translate_button = ttk.Button(body, text='Перевести текст', command=self.translate_text)
        self.translate_button.grid(row=4, column=0, sticky='w', pady=(12, 0))
        ttk.Button(body, text='Копировать перевод', command=self.copy).grid(row=4, column=2, sticky='e', pady=(12, 0))
        footer = ttk.Frame(body)
        footer.grid(row=5, column=0, columnspan=3, sticky='ew', pady=(8, 0))
        controls = ttk.Frame(footer)
        controls.pack(side='right')
        self.notes_button = ttk.Button(controls, text='История обновлений', compound='image',
                                       style='Icon.TButton', command=self.open_release_notes)
        self.notes_button.pack(side='right')
        self.update_button = ttk.Button(controls, style='Icon.TButton', command=self.show_update_offer)
        self.status_label = ttk.Label(footer, textvariable=self.status, wraplength=500)
        self.status_label.pack(side='left', fill='x', expand=True)

    def update_bell(self):
        palette = PALETTES[self.theme]
        icon = Image.new('RGBA', (72, 72))
        draw = ImageDraw.Draw(icon)
        color = palette['text']
        draw.arc((17, 11, 53, 49), 180, 360, fill=color, width=5)
        draw.line(((19, 30), (19, 43), (11, 54), (59, 54), (51, 43), (51, 30)),
                  fill=color, width=5, joint='curve')
        draw.arc((28, 51, 42, 66), 0, 180, fill=color, width=5)
        if self.notes_unread or self.update_unread():
            draw.ellipse((48, 4, 69, 25), fill='#e94b60', outline=palette['control'], width=3)
        size = round(24 * float(self.window.tk.call('tk', 'scaling')) / (4 / 3))
        self.bell_image = ImageTk.PhotoImage(icon.resize((size, size), Image.Resampling.LANCZOS))
        self.notes_button.configure(image=self.bell_image)

    def update_unread(self):
        return (self.update_notifications and self.available_update is not None
                and self.available_update != self.seen_update)

    def sync_update_controls(self):
        version = self.available_update if self.update_notifications else None
        unread = self.update_unread()
        if unread:
            self.update_button.configure(text=f'Доступно обновление {version}')
            self.update_button.pack(side='right', padx=(0, 6))
        else:
            self.update_button.pack_forget()
        self.status_label.configure(wraplength=360 if unread else 500)
        if self.notes_window is not None:
            if version:
                self.release_button.configure(text=f'Обновление {version} · Открыть GitHub')
                self.release_button.pack(fill='x', pady=(0, 5), before=self.notes_text.master)
            else:
                self.release_button.pack_forget()
        self.update_bell()

    def start_update_check(self):
        self.update_job = None
        if self.update_notifications:
            Thread(target=self.fetch_update, args=(self.update_generation,), daemon=True).start()
            self.update_job = self.window.after(CHECK_INTERVAL_MS, self.start_update_check)

    def fetch_update(self, generation):
        self.messages.put(('online-update', (generation, check_for_update(VERSION))))

    def set_update_notifications(self, enabled):
        self.update_notifications = enabled
        self.update_generation += 1
        if self.update_job is not None:
            self.window.after_cancel(self.update_job)
            self.update_job = None
        if enabled:
            self.update_job = self.window.after(300, self.start_update_check)
        self.sync_update_controls()

    def receive_update(self, generation, version):
        if not self.update_notifications or generation != self.update_generation or version is None:
            return
        self.available_update = version
        if (self.update_unread() and self.window.state() in ('withdrawn', 'iconic')
                and version != self.announced_update
                and self.tray.notify(APP_NAME, f'Доступна версия {version}. Нажми, чтобы посмотреть обновление.')):
            self.announced_update = version
            try:
                save_settings(self.settings_path, {'announced_online_update': version})
            except OSError:
                pass
        self.sync_update_controls()

    def show_update_offer(self):
        if self.update_notifications and self.available_update and self.notes_window is None:
            self.open_release_notes()

    def open_update_release(self):
        if self.update_notifications and (url := release_url(self.available_update)):
            webbrowser.open(url)

    def open_release_notes(self):
        if self.notes_window is not None:
            self.close_release_notes()
            return
        panel = self.notes_window = tk.Frame(self.window, padx=1, pady=1)
        frame = ttk.Frame(panel, padding=6)
        frame.pack(fill='both', expand=True)
        header = ttk.Frame(frame)
        header.pack(fill='x', pady=(0, 4))
        ttk.Label(header, text='История обновлений', font=('Segoe UI Semibold', 10)).pack(side='left')
        self.style.configure('NotesClose.TButton', padding=(1, 0), font=('Segoe UI Symbol', 10))
        self.notes_close_button = ttk.Button(header, text='×', style='NotesClose.TButton', width=2,
                                             command=self.close_release_notes)
        self.notes_close_button.pack(side='right')
        self.release_button = ttk.Button(frame, style='Icon.TButton', command=self.open_update_release)
        content = ttk.Frame(frame)
        content.pack(fill='both', expand=True)
        scroll = ttk.Scrollbar(content)
        scroll.pack(side='right', fill='y')
        self.notes_text = tk.Text(content, wrap='word', font=('Segoe UI', 10), padx=7, pady=4,
                                  width=1, height=1, relief='flat', yscrollcommand=scroll.set)
        self.notes_text.pack(fill='both', expand=True)
        scroll.configure(command=self.notes_text.yview)
        self.notes_text.tag_configure('version', font=('Segoe UI Semibold', 10))
        self.notes_text.tag_configure('entry_gap', spacing1=5)
        for index, (version, changes) in enumerate(RELEASES):
            tags = ('version', 'entry_gap') if index else ('version',)
            self.notes_text.insert('end', f'{version}\n', tags)
            self.notes_text.insert('end', f'{changes}\n')
        self.notes_text.configure(state='disabled')

        seen = {}
        if self.notes_unread:
            seen['seen_version'] = VERSION
        if self.update_unread():
            seen['seen_online_update'] = self.available_update
        if seen:
            try:
                save_settings(self.settings_path, seen)
            except OSError as error:
                self.status.set(f'Не удалось сохранить отметку о просмотре. {error}')
            else:
                self.notes_unread = False
                self.seen_update = seen.get('seen_online_update', self.seen_update)
        self.apply_theme()
        self.sync_update_controls()
        self.layout_release_notes()
        self.window.update_idletasks()
        self.notes_outside_click = OutsideClick(self.handle, panel.winfo_id(), self.notes_button.winfo_id())

    def layout_release_notes(self, event=None):
        panel = self.notes_window
        if panel is None or (event is not None and
                             event.widget not in (self.window, self.notes_button, self.notes_button.master,
                                                  self.notes_button.master.master)):
            return
        button = self.notes_button
        right = button.winfo_rootx() - self.window.winfo_rootx() + button.winfo_width()
        bottom = button.winfo_rooty() - self.window.winfo_rooty() - 6
        panel.place(x=right, y=bottom, anchor='se', width=min(350, max(1, right - 12)),
                    height=min(230, max(1, bottom - 12)))
        panel.lift()

    def dismiss_notes_on_click(self, event):
        panel = self.notes_window
        widget = event.widget
        if panel is not None and widget not in (panel, self.notes_button) and not str(widget).startswith(f'{panel}.'):
            self.close_release_notes()

    def close_release_notes(self):
        if self.notes_outside_click is not None:
            self.notes_outside_click.close()
            self.notes_outside_click = None
        if self.notes_window is not None:
            panel, self.notes_window = self.notes_window, None
            panel.destroy()

    def resize_source_hint(self, event):
        self.source_hint.configure(wraplength=max(1, event.width - 26))

    def update_source_hint(self):
        if self.source.compare('1.0', '==', 'end-1c'):
            self.source_hint.place(x=13, y=12)
        else:
            self.source_hint.place_forget()

    def set_source_text(self, text):
        self.replace(self.source, text)
        self.source.edit_modified(False)
        self.update_source_hint()

    def source_changed(self, _event):
        if self.source.edit_modified():
            self.source.edit_modified(False)
            self.update_source_hint()
            self.schedule_auto_translation()

    def select_source_language(self, _event):
        chosen = tuple(LANGUAGE_OPTIONS)[self.language_picker.current()]
        try:
            save_source_language(self.settings_path, chosen)
        except OSError as error:
            self.status.set(f'Не удалось сохранить язык оригинала. {error}')
        self.source_language = chosen
        self.schedule_auto_translation()

    def select_target_language(self, _event):
        self.target_language = tuple(TARGET_CHOICES)[self.target_picker.current()]
        try:
            save_settings(self.settings_path, {'target_language': self.target_language})
        except OSError as error:
            self.status.set(f'Не удалось сохранить язык перевода. {error}')
        self.schedule_auto_translation()

    def swap_translation(self):
        if self.busy or self.capturing:
            return
        self.cancel_auto_translation()
        original = self.source.get('1.0', 'end-1c')
        translated = self.output.get('1.0', 'end-1c')
        source = self.source_language
        if source == AUTO:
            if self.last_translation and original.strip() == self.last_translation[0]:
                source = self.last_translation[1]
            else:
                source = detect_language(original)
        target = resolve_target(self.target_language, source, original)
        if source == AUTO:
            source = 'en' if target == 'ru' else 'ru'
        self.source_language, self.target_language = target, source
        self.language_picker.current(tuple(LANGUAGE_OPTIONS).index(target))
        self.target_picker.current(tuple(TARGET_CHOICES).index(source))
        if translated:
            self.set_source_text(translated)
            self.replace(self.output, original, readonly=True)
        self.last_translation = None
        self.status.set(f'Языки поменялись местами{self.translation_label(target, source)}.')
        try:
            save_settings(self.settings_path, {'source_language': target, 'target_language': source})
        except OSError as error:
            self.status.set(f'Не удалось сохранить языки. {error}')

    def editor(self, parent, column):
        frame = ttk.Frame(parent)
        frame.grid(row=3, column=column, sticky='nsew')
        widget = tk.Text(frame, wrap='word', font=('Segoe UI', 12), width=24, height=8,
                         relief='flat', padx=12, pady=10, highlightthickness=1, undo=True,
                         exportselection=False)
        scroll = ttk.Scrollbar(frame, orient='vertical', command=widget.yview)
        widget.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        widget.pack(side='left', fill='both', expand=True)
        self.bind_clipboard(widget, allow_paste=True)
        return widget

    def register_hotkey(self, identifier, shortcut):
        return bool(self.old_window_proc and USER32.RegisterHotKey(
            self.handle, identifier, 0x4000 | shortcut.modifiers, shortcut.key,
        ))

    @staticmethod
    def hotkey_error(shortcut, error):
        if error == 1409:
            return f'{shortcut.label} уже используется. Выбери другое сочетание.'
        return f'Не удалось назначить {shortcut.label}. Попробуй другое сочетание.'

    def apply_preferences(self, shortcut, theme, auto_translate=None, update_notifications=None):
        if shortcut == STANDARD_COPY:
            raise ValueError('Ctrl+C используется для копирования. Для захвата выбери другое сочетание.')
        changing_options = (auto_translate not in (None, self.auto_translate)
                            or update_notifications not in (None, self.update_notifications))
        if shortcut == self.shortcut and theme == self.theme and self.hotkey and not changing_options:
            return
        identifier = None
        if shortcut != self.shortcut or (not self.hotkey and theme == self.theme and not changing_options):
            identifier = 3 - self.hotkey_id if self.hotkey else self.hotkey_id
            if not self.register_hotkey(identifier, shortcut):
                raise ValueError(self.hotkey_error(shortcut, ctypes.get_last_error()))
        try:
            save_preferences(self.settings_path, shortcut, theme, auto_translate=auto_translate,
                             update_notifications=update_notifications)
        except OSError as error:
            if identifier is not None:
                USER32.UnregisterHotKey(self.handle, identifier)
            raise ValueError('Не удалось записать настройки. Проверь, доступна ли папка программы для записи.') from error
        if identifier is not None:
            if self.hotkey:
                USER32.UnregisterHotKey(self.handle, self.hotkey_id)
            self.shortcut, self.hotkey_id, self.hotkey = shortcut, identifier, True
            self.status.set(f'Готов к захвату · {shortcut.label}')
        if theme != self.theme:
            self.theme = theme
            self.apply_theme()
        if auto_translate is not None and auto_translate != self.auto_translate:
            self.auto_translate = auto_translate
            self.schedule_auto_translation()
        if update_notifications is not None and update_notifications != self.update_notifications:
            self.set_update_notifications(update_notifications)

    def open_settings(self):
        if self.settings_window is not None:
            self.settings_window.lift()
            return
        dialog = tk.Toplevel(self.window)
        self.settings_window = dialog
        dialog.title('Настройки')
        dialog.transient(self.window)
        dialog.resizable(False, False)
        dialog.configure(background=PALETTES[self.theme]['background'])
        frame = ttk.Frame(dialog, padding=18)
        frame.pack(fill='both', expand=True)
        ttk.Label(frame, text='Горячая клавиша для выделения области').pack(anchor='w')
        ttk.Label(frame, text='Нажми сочетание с Ctrl, Alt или Shift в поле ниже.').pack(anchor='w', pady=(4, 10))
        candidate = self.shortcut
        label = tk.StringVar(value=candidate.label)
        field = ttk.Entry(frame, textvariable=label, state='readonly', width=34, font=('Segoe UI', 12))
        field.pack(fill='x')
        feedback = tk.StringVar()
        ttk.Label(frame, textvariable=feedback, wraplength=355).pack(anchor='w', fill='x', pady=(7, 9))
        ttk.Label(frame, text='Тема оформления').pack(anchor='w')
        themes = ttk.Frame(frame)
        themes.pack(anchor='w', pady=(5, 16))
        theme = tk.StringVar(value=self.theme)
        ttk.Radiobutton(themes, text='Светлая', variable=theme, value='light').pack(side='left', padx=(0, 16))
        ttk.Radiobutton(themes, text='Тёмная', variable=theme, value='dark').pack(side='left')
        auto_translate = tk.BooleanVar(value=self.auto_translate)
        ttk.Checkbutton(frame, text='Переводить через секунду после ввода',
                        variable=auto_translate).pack(anchor='w', pady=(0, 6))
        update_notifications = tk.BooleanVar(value=self.update_notifications)
        ttk.Checkbutton(frame, text='Уведомлять об обновлениях',
                        variable=update_notifications).pack(anchor='w', pady=(0, 16))

        def choose(shortcut):
            nonlocal candidate
            candidate = shortcut
            label.set(shortcut.label)
            feedback.set('')

        def record(event):
            if event.keysym in ('Tab', 'ISO_Left_Tab', 'Escape', 'Shift_L', 'Shift_R',
                                'Control_L', 'Control_R', 'Alt_L', 'Alt_R'):
                return None
            modifiers = (CTRL if event.state & 0x0004 else 0) | (SHIFT if event.state & 0x0001 else 0)
            if event.state & 0x20000:
                modifiers |= ALT
            for virtual_key, modifier in ((0x11, CTRL), (0x12, ALT), (0x10, SHIFT)):
                if USER32.GetKeyState(virtual_key) < 0:
                    modifiers |= modifier
            try:
                choose(Hotkey(modifiers, event.keycode))
            except ValueError as error:
                feedback.set(str(error))
            return 'break'

        def dismiss():
            self.settings_window = None
            dialog.destroy()

        def apply():
            try:
                self.apply_preferences(candidate, theme.get(), auto_translate.get(), update_notifications.get())
            except ValueError as error:
                feedback.set(str(error))
            else:
                dismiss()

        actions = ttk.Frame(frame)
        actions.pack(fill='x')
        ttk.Button(actions, text='По умолчанию', command=lambda: choose(DEFAULT_HOTKEY)).pack(side='left')
        ttk.Button(actions, text='Сохранить', style='Accent.TButton', command=apply).pack(side='right')
        ttk.Button(actions, text='Отмена', command=dismiss).pack(side='right', padx=6)
        field.bind('<KeyPress>', record)
        dialog.bind('<Escape>', lambda _: dismiss())
        dialog.protocol('WM_DELETE_WINDOW', dismiss)
        dialog.update_idletasks()
        self.theme_titlebar(dialog)
        dialog.grab_set()
        field.focus_set()

    def window_message(self, handle, message, wparam, lparam):
        if message == POPUP_OUTSIDE_CLICK:
            self.messages.put(('popup-outside-click', wparam))
            return 0
        if message == WM_HOTKEY and wparam == self.hotkey_id:
            self.pending_capture = self.settings_window is None
            return 0
        if message == self.tray.message:
            event = lparam & 0xFFFF
            if event in (0x0202, 0x0400, 0x0401):
                self.messages.put(('tray-open', None))
            elif event == NOTIFICATION_CLICK:
                self.messages.put(('tray-update', None))
            elif event in (0x007B, 0x0205):
                self.messages.put(('tray-menu', None))
            return 0
        if message == self.tray.restart_message and self.tray.active:
            self.messages.put(('tray-restart', None))
        return USER32.CallWindowProcW(self.old_window_proc, handle, message, wparam, lparam)

    def poll(self):
        if self.pending_capture:
            self.pending_capture = False
            self.capture()
        while True:
            try:
                kind, value = self.messages.get_nowait()
            except Empty:
                break
            if kind == 'popup-outside-click':
                if self.popup is not None and value == self.popup.handle:
                    self.close_popup()
                if self.notes_outside_click is not None and value == self.notes_outside_click.handle:
                    self.close_release_notes()
            elif kind == 'double-copy':
                if not (self.busy or self.capturing or self.settings_window):
                    if self.clipboard_job is not None:
                        self.window.after_cancel(self.clipboard_job)
                    self.read_copied_text(*value, deadline=monotonic() + 0.65)
            elif kind == 'tray-open':
                self.restore_from_tray()
            elif kind == 'online-update':
                self.receive_update(*value)
            elif kind == 'tray-update':
                if self.update_notifications and self.available_update:
                    self.restore_from_tray()
                    self.show_update_offer()
            elif kind == 'tray-menu':
                action = self.tray.choose_menu()
                if action == EXIT:
                    self.close()
                    return
                if action == OPEN:
                    self.restore_from_tray()
            elif kind == 'tray-restart':
                if not self.tray.add():
                    self.restore_from_tray()
            elif kind == 'source':
                self.set_source_text(value)
            elif kind == 'model-progress':
                if value == MODEL_BYTES:
                    self.status.set('Проверяю скачанную модель…')
                else:
                    percent = value * 100 // MODEL_BYTES
                    self.status.set(f'Скачиваю модель · {percent}% · {value / 1e9:.2f} из 7,56 ГБ'.replace('.', ','))
            elif kind == 'model-ready':
                self.needs_model = self.model_downloading = False
                self.model_button.pack_forget()
                self.status.set('Модель скачана. Подготавливаю перевод…')
            elif kind == 'model-error':
                self.model_downloading = False
                self.model_button.configure(text='Повторить загрузку', state='normal')
                self.status.set(f'Не удалось скачать модель. {value}')
            elif kind == 'status':
                self.status.set(value)
                if self.popup is not None:
                    self.popup.show(value)
            elif kind == 'prepared':
                if self.hotkey and not self.busy:
                    self.status.set(f'Готов к захвату · {self.shortcut.label}' if value else
                                    f'Продолжу подготовку при первом переводе · {self.shortcut.label}')
            else:
                submitted_text, self.typed_request = self.typed_request, None
                self.set_busy(False)
                if submitted_text is not None and self.editor_text() != submitted_text:
                    manual, self.translate_when_ready = self.translate_when_ready, False
                    if manual or (self.auto_translate and self.auto_job is None):
                        if self.editor_text():
                            self.translate_text()
                    continue
                self.translate_when_ready = False
                if kind == 'translation':
                    value, code, target, original = value
                    self.last_translation = (original, code)
                    self.replace(self.output, value, readonly=True)
                    self.status.set(f'Перевод готов{self.translation_label(code, target)}.')
                else:
                    self.status.set(value)
                if self.popup is not None:
                    self.popup.show(value, ready=kind == 'translation')
        self.poll_job = self.window.after(25, self.poll)

    def register_startup_tray_icon(self):
        self.tray_retry_job = None
        if not self.tray.active and not self.tray.add():
            # Explorer may not have created the notification area yet at sign-in.
            self.tray_retry_job = self.window.after(1000, self.register_startup_tray_icon)

    def hide_to_tray(self):
        self.close_release_notes()
        self.cancel_auto_translation()
        if not self.tray.active and not self.tray.add():
            self.window.iconify()
            self.status.set('Значок в трее недоступен. Окно свёрнуто на панель задач.')
            return
        self.tray_maximized = self.window.state() == 'zoomed'
        self.window.withdraw()

    def restore_from_tray(self):
        if self.capturing:
            return
        self.close_popup()
        was_hidden = self.window.state() == 'withdrawn'
        self.window.deiconify()
        if was_hidden and self.tray_maximized:
            self.window.state('zoomed')
        self.window.lift()
        self.window.focus_force()

    def capture(self):
        if self.busy or self.capturing or not self.model_available():
            return
        self.cancel_auto_translation()
        self.close_release_notes()
        self.close_popup()
        self.capturing = True
        self.previous_state = self.window.state()
        self.window.withdraw()
        self.capture_job = self.window.after(180, self.show_selection)

    def show_selection(self):
        self.capture_job = None
        try:
            USER32.GetSystemMetrics.restype = ctypes.c_int
            origin = USER32.GetSystemMetrics(76), USER32.GetSystemMetrics(77)
            self.selection = Selection(self.window, ImageGrab.grab(all_screens=True), origin, self.selection_finished)
        except Exception as error:
            self.selection_finished(None)
            self.status.set(f'Не удалось захватить экран. {error}')

    def selection_finished(self, image, bounds=None):
        self.selection = None
        self.capturing = False
        if image is not None:
            if self.previous_state != 'withdrawn':
                self.tray_maximized = self.previous_state == 'zoomed'
            if not self.tray.active:
                self.tray.add()
            if self.begin(image=image):
                self.show_translation_popup(bounds)
            return
        if self.previous_state == 'withdrawn':
            return
        self.window.deiconify()
        if self.previous_state == 'iconic':
            self.window.iconify()
        elif self.previous_state == 'zoomed':
            self.window.state('zoomed')

    def close_popup(self):
        if self.popup is not None:
            popup, self.popup = self.popup, None
            popup.destroy()
            if not self.tray.active:
                self.window.deiconify()

    def show_translation_popup(self, bounds):
        self.popup = CapturePopup(self.window, bounds, PALETTES[self.theme],
                                  self.copy, self.restore_from_tray, self.close_popup)
        self.bind_clipboard(self.popup.text, allow_paste=False)
        self.popup.show(self.status.get())

    def bind_clipboard(self, widget, *, allow_paste):
        menu = tk.Menu(widget, tearoff=False)
        menu.add_command(label='Копировать', command=lambda: self.copy_selection(widget))
        if allow_paste:
            menu.add_command(label='Вставить', command=lambda: self.paste_selection(widget))

        def clipboard_key(event):
            if not event.state & (0x0001 | 0x20000):
                if event.keycode == VK_C:
                    return self.copy_selection(widget)
                if event.keycode == ord('V') and allow_paste:
                    return self.paste_selection(widget)

        def context_menu(event):
            palette = PALETTES[self.theme]
            menu.configure(background=palette['surface'], foreground=palette['text'],
                           activebackground=palette['accent'], activeforeground='white')
            selected = bool(widget.tag_ranges('sel'))
            widget.focus_set()
            if not selected:
                widget.mark_set('insert', f'@{event.x},{event.y}')
            menu.entryconfigure(0, state='normal' if selected else 'disabled')
            if allow_paste:
                menu.entryconfigure(1, state='normal' if self.can_paste(widget) else 'disabled')
            try:
                menu.tk_popup(event.x_root, event.y_root)
            finally:
                menu.grab_release()
            return 'break'

        widget.bind('<Control-KeyPress>', clipboard_key)
        widget.bind('<<Copy>>', lambda _: self.copy_selection(widget))
        if allow_paste:
            widget.bind('<<Paste>>', lambda _: self.paste_selection(widget))
        widget.bind('<Button-3>', context_menu)

    def copy_selection(self, widget):
        if widget.tag_ranges('sel'):
            self.write_clipboard(widget.get('sel.first', 'sel.last'), 'Текст скопирован.')
        return 'break'

    def can_paste(self, widget):
        return not self.capturing and (widget.cget('state') != 'disabled'
                                       or (widget is self.output and not self.busy))

    def paste_selection(self, widget):
        if not self.can_paste(widget):
            return 'break'
        try:
            text = self.window.clipboard_get()
        except tk.TclError:
            self.status.set('В буфере обмена нет доступного текста.')
            return 'break'
        if text:
            state = widget.cget('state')
            widget.configure(state='normal')
            try:
                if widget.tag_ranges('sel'):
                    widget.mark_set('insert', 'sel.first')
                widget.tk.call('tk::TextInsert', widget._w, text)
            finally:
                widget.configure(state=state)
        return 'break'

    def read_copied_text(self, foreground, sequence, point, *, deadline):
        self.clipboard_job = None
        if (self.busy or self.capturing or self.settings_window
                or COPY_USER32.GetForegroundWindow() != foreground):
            return
        if COPY_USER32.GetClipboardSequenceNumber() != sequence:
            try:
                text = self.window.clipboard_get().strip()
            except tk.TclError:
                pass  # The foreground app can still have the clipboard open.
            else:
                if text:
                    self.close_popup()
                    self.set_source_text(text)
                    if self.begin(text=text):
                        self.show_translation_popup((*point, *point))
                return
        if monotonic() < deadline:
            self.clipboard_job = self.window.after(
                30, lambda: self.read_copied_text(foreground, sequence, point, deadline=deadline)
            )

    def open_image(self):
        if not self.model_available():
            return
        self.cancel_auto_translation()
        path = filedialog.askopenfilename(parent=self.window, title='Открыть скриншот', filetypes=[
            ('Изображения', '*.png *.jpg *.jpeg *.bmp *.webp *.tif *.tiff'), ('Все файлы', '*.*'),
        ])
        if path:
            self.begin(path=path)

    def editor_text(self):
        return self.source.get('1.0', 'end-1c').strip()

    def cancel_auto_translation(self):
        if self.auto_job is not None:
            self.window.after_cancel(self.auto_job)
            self.auto_job = None

    def schedule_auto_translation(self):
        self.cancel_auto_translation()
        if self.auto_translate and self.editor_text():
            self.auto_job = self.window.after(1000, self.run_auto_translation)

    def run_auto_translation(self):
        self.auto_job = None
        if self.auto_translate and not (self.busy or self.capturing):
            self.translate_text()

    def translate_on_enter(self, _event):
        self.translate_text()
        return 'break'

    def insert_source_newline(self, _event):
        self.source.tk.call('tk::TextInsert', self.source._w, '\n')
        return 'break'

    def translate_text(self):
        self.cancel_auto_translation()
        text = self.editor_text()
        if self.busy:
            if self.typed_request is not None and text != self.typed_request:
                self.translate_when_ready = True
            return
        if text:
            self.close_popup()
            self.begin(text=text, typed=True)
        else:
            self.status.set('Выдели текст на экране или вставь его в левое поле.')

    def begin(self, *, image=None, path=None, text=None, typed=False):
        if self.busy or self.capturing or not self.model_available():
            return False
        self.cancel_auto_translation()
        self.typed_request = text if typed else None
        self.set_busy(True)
        self.replace(self.output, '', readonly=True)
        if text is None:
            self.set_source_text('')
        if not self.preload_done.is_set():
            self.status.set('Дожидаюсь подготовки перевода…')
        else:
            self.status.set('Распознаю текст…' if text is None else 'Перевожу…')
        Thread(target=self.process, args=(image, path, text, self.source_language, self.target_language),
               daemon=True).start()
        return True

    def model_available(self):
        if not self.needs_model:
            return True
        if self.window.state() == 'withdrawn':
            self.restore_from_tray()
        return False

    def start_model_download(self):
        if not self.needs_model or self.model_downloading:
            return
        self.model_downloading = True
        self.model_button.configure(text='Загрузка модели…', state='disabled')
        self.status.set('Подключаюсь для загрузки модели · 7,56 ГБ')
        Thread(target=self.install_model, daemon=True).start()

    def install_model(self):
        last_update = 0.0

        def progress(size):
            nonlocal last_update
            now = monotonic()
            if now - last_update >= 0.3 or size == MODEL_BYTES:
                self.messages.put(('model-progress', size))
                last_update = now

        try:
            result = download_model(self.translator.folder, progress, self.translator.closed)
        except (OSError, RuntimeError, HTTPException) as error:
            self.messages.put(('model-error', str(error)))
            return
        if result is not None and not self.translator.closed.is_set():
            self.messages.put(('model-ready', None))
            self.prepare_translation()

    def prepare_translation(self):
        ready = False
        try:
            self.translator.translate('Graphics settings\nFrame rate limit\nWindow mode\nShadow quality\nMotion blur\nApply changes')
            if not self.translator.closed.is_set():
                recognizer = Recognizer()
                recognizer.warm_up()
                self.recognizer = recognizer
                ready = True
        except Exception:
            # The next request can retry loading and show the actual error if it persists.
            pass
        finally:
            self.messages.put(('prepared', ready))
            self.preload_done.set()

    @staticmethod
    def translation_label(code, target):
        label = TARGET_OPTIONS[target].lower()
        return f' · {TARGET_OPTIONS[code]} → {label}' if code in TARGET_OPTIONS else f' · {label}'

    def process(self, image, path, text, code, target):
        try:
            self.preload_done.wait()
            if self.translator.closed.is_set():
                return
            if text is None:
                self.messages.put(('status', 'Распознаю текст…'))
                if self.recognizer is None:
                    self.recognizer = Recognizer()
                text = self.recognizer(load_image(path) if path else image, code)
                self.messages.put(('source', text))
                if not text:
                    self.messages.put(('error', 'Текст не найден. Попробуй выделить другую область.'))
                    return
            if code == AUTO:
                code = detect_language(text)
            target = resolve_target(target, code, text)
            self.messages.put(('status', f'Перевожу…{self.translation_label(code, target)}'))
            self.messages.put(('translation', (self.translator.translate(text, code, target), code, target, text)))
        except Exception as error:
            self.messages.put(('error', f'Не получилось перевести. {error}'))

    def set_busy(self, busy):
        self.busy = busy
        for widget in (self.capture_button, self.file_button, self.translate_button):
            widget.configure(state='disabled' if busy else 'normal')
        self.source.configure(state='disabled' if busy and self.typed_request is None else 'normal')
        for picker in (self.language_picker, self.target_picker):
            picker.configure(state='disabled' if busy else 'readonly')
        self.swap_button.configure(state='disabled' if busy else 'normal')

    @staticmethod
    def replace(widget, text, readonly=False):
        state = widget.cget('state')
        widget.configure(state='normal')
        widget.delete('1.0', 'end')
        widget.insert('1.0', text)
        widget.configure(state='disabled' if readonly else state)

    def copy(self):
        text = self.output.get('1.0', 'end-1c')
        if text:
            self.write_clipboard(text, 'Перевод скопирован.')

    def write_clipboard(self, text, confirmation):
        try:
            self.window.clipboard_clear()
            self.window.clipboard_append(text)
        except tk.TclError:
            self.status.set('Не удалось скопировать текст. Попробуй ещё раз.')
        else:
            self.status.set(confirmation)

    def close(self):
        self.window.after_cancel(self.poll_job)
        if self.update_job is not None:
            self.window.after_cancel(self.update_job)
        self.close_release_notes()
        self.cancel_auto_translation()
        if self.tray_retry_job is not None:
            self.window.after_cancel(self.tray_retry_job)
        self.copy_shortcut.close()
        if self.clipboard_job is not None:
            self.window.after_cancel(self.clipboard_job)
        if self.popup is not None:
            self.popup.destroy()
            self.popup = None
        if self.capture_job is not None:
            self.window.after_cancel(self.capture_job)
        if self.hotkey:
            USER32.UnregisterHotKey(self.handle, self.hotkey_id)
        self.tray.remove()
        if self.old_window_proc:
            USER32.SetWindowLongPtrW(self.handle, -4, self.old_window_proc)
        try:
            self.translator.close()
        finally:
            self.window.destroy()


def main():
    USER32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    window = tk.Tk()
    args = sys.argv[1:]
    start_in_tray = '--tray' in args
    app = ScreenTranslator(window, start_in_tray=start_in_tray)
    if args and not start_in_tray:
        window.after(100, lambda: app.begin(path=args[0]))
    window.mainloop()


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        if '--tray' not in sys.argv[1:]:
            messagebox.showerror(APP_NAME, f'Не удалось запустить приложение.\n{error}')
        else:
            raise
