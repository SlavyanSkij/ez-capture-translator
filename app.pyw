from collections import OrderedDict, deque
import ctypes
from ctypes import wintypes
from hashlib import blake2b
from http.client import HTTPException
from pathlib import Path
from queue import Empty, Queue
import os
import shutil
import sys
from threading import Event, Lock, Thread
from time import monotonic
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import webbrowser
import sqlite3

from app_update import lock_installation, portable_build, prepare_patch, recover_patch, report_error, start_installer


ROOT = Path(__file__).resolve().parent
if __name__ == '__main__' and portable_build(ROOT):
    try:
        # Acquire before importing modules that may need recovery.
        installation_lock = lock_installation(ROOT)
        if recover_patch(ROOT):
            installation_lock.close()
            os.execv(sys.executable, [sys.executable, '-E', '-s', '-B', *sys.argv])
    except (OSError, RuntimeError, ValueError) as error:
        if '--tray' not in sys.argv[1:]:
            report_error(f'Не удалось открыть приложение.\n{error}')
        sys.exit(1)

from PIL import Image, ImageDraw, ImageGrab, ImageTk

import autostart
from app_tools import AppTools
from performance import Performance
from capture_popup import POPUP_OUTSIDE_CLICK, CapturePopup, OutsideClick, monitor_work_area
from copy_shortcut import CopyShortcut, USER32 as COPY_USER32, VK_C
from engine import load_image, protected_translation_items, Recognizer, TranslationCancelled
from game_capture import RegionWatcher, client_bounds, foreground_window, relative_region, restore_region, window_profile
from hotkeys import (ALT, CTRL, SHIFT, DEFAULT_HOTKEY, Hotkey, load_preferences,
                     load_source_language, read_settings, save_preferences, save_settings)
from languages import AUTO, TRANSLATION_LANGUAGES, resolve_direction, resolve_target
from model_download import MODELS, SMALL_MODEL, download_model, find_model
from model_manager import open_model_manager
from release_notes import RELEASES, VERSION
from tray import EXIT, NOTIFICATION_CLICK, OPEN, TrayIcon
from tools_panel import ToolsPanel, parse_overlay
from desktop_ui import Desktop, SettingsTabs, system_theme, install_focus_cues
from language_menu import attach_picker
from vision import vision_available
from update_check import CHECK_INTERVAL_MS, check_for_update, release_url
from workspace_data import WorkspaceData, build_prompt_context, cache_key


APP_NAME = 'EZ Capture Translator'
TARGET_OPTIONS = {code: info[0] for code, info in TRANSLATION_LANGUAGES.items()}
LANGUAGE_OPTIONS = {AUTO: 'Определять автоматически', **TARGET_OPTIONS}
TARGET_CHOICES = {AUTO: 'Русский ↔ английский', **TARGET_OPTIONS}
APP_ICON = ROOT / 'EZ Capture Translator.ico'
USER32 = ctypes.WinDLL('user32', use_last_error=True)
SHELL32 = ctypes.WinDLL('shell32')
SHELL32.DragAcceptFiles.argtypes = [wintypes.HWND, wintypes.BOOL]
SHELL32.DragAcceptFiles.restype = None
SHELL32.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
SHELL32.DragQueryFileW.restype = wintypes.UINT
SHELL32.DragFinish.argtypes = [wintypes.HANDLE]
SHELL32.DragFinish.restype = None
DWM = ctypes.WinDLL('dwmapi')
DWM.DwmSetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
USER32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
USER32.SetWindowLongPtrW.restype = ctypes.c_void_p
USER32.CallWindowProcW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
USER32.CallWindowProcW.restype = ctypes.c_ssize_t
USER32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
USER32.GetAncestor.restype = wintypes.HWND
USER32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
USER32.IsIconic.argtypes = [wintypes.HWND]
USER32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                               ctypes.c_int, ctypes.c_int, wintypes.UINT]
USER32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
USER32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
USER32.GetKeyState.argtypes = [ctypes.c_int]
USER32.GetKeyState.restype = ctypes.c_short
WM_HOTKEY = 0x0312
WM_DROPFILES = 0x0233
HOTKEY_ID = 1
OVERLAY_HOTKEYS = {
    'toggle_game_mode': Hotkey(CTRL | ALT, ord('O')),
    'toggle_popup_interaction': Hotkey(CTRL | ALT, ord('I')),
}
STANDARD_COPY = Hotkey(CTRL, VK_C)
CAPTURE_SLOTS = ('Диалог', 'Меню', 'Задания')
IMAGE_SUFFIXES = {'.png', '.jpg', '.jpeg', '.bmp', '.webp', '.tif', '.tiff', '.gif'}
TRANSLATION_STYLES = {
    'natural': '', 'literal': 'Переводи близко к оригиналу, сохраняя значение и структуру.',
    'literary': 'Передай образность и тон оригинала, не добавляя новых деталей.',
    'technical': 'Используй точную техническую терминологию, сохраняй единицы и идентификаторы.',
    'subtitle': 'Дай краткий, легко читаемый перевод для субтитров, сохраняя важные детали.',
}
PALETTES = {
    'light': dict(background='#f3f5f8', text='#192939', surface='#ffffff', border='#c6d0dc',
                  control='#e8edf3', hover='#d7e3f2', muted='#566678', accent='#087961', pressed='#065b49'),
    'dark': dict(background='#10151e', text='#e6edf7', surface='#19212e', border='#344358',
                 control='#233044', hover='#324860', muted='#a7b6c8', accent='#087c67', pressed='#086652'),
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


class ScreenTranslator(Desktop, Performance, AppTools):
    def __init__(self, window, settings_path=ROOT / 'settings.json', *, check_model=True, start_in_tray=False):
        if start_in_tray:
            window.withdraw()
        self.window = window
        settings = read_settings(settings_path)
        self.backend_mode = settings.get('backend_mode', 'auto')
        if self.backend_mode not in ('auto', 'gpu', 'cpu'):
            self.backend_mode = 'auto'
        self.gpu_layers = settings.get('gpu_layers')
        if type(self.gpu_layers) is not int or not 1 <= self.gpu_layers <= 99:
            self.gpu_layers = None
        self.cpu_threads = settings.get('cpu_threads')
        if type(self.cpu_threads) is not int or not 1 <= self.cpu_threads <= 128:
            self.cpu_threads = None
        self.init_resources(ROOT, settings)
        self.detailed_timing = settings.get('detailed_timing') is True
        self.ocr_mode = settings.get('ocr_mode', 'normal')
        if self.ocr_mode not in ('normal', 'contrast', 'invert', 'upscale', 'vision'):
            self.ocr_mode = 'normal'
        self.translation_style = settings.get('translation_style', 'natural')
        if self.translation_style not in TRANSLATION_STYLES:
            self.translation_style = 'natural'
        self.load_speech_settings(settings)
        self.overlay = parse_overlay(settings.get('overlay'))
        self.workspace_data = WorkspaceData(Path(settings_path).with_name('translations.sqlite3'))
        self.store_history = settings.get('store_history') is True
        self.memory_cache = OrderedDict()
        self.popup_options = self.parse_popup_options(settings.get('popup_options'))
        self.game_profiles = settings.get('game_profiles')
        if not isinstance(self.game_profiles, dict):
            self.game_profiles = {}
        self.capture_slot = tk.StringVar(master=window, value=CAPTURE_SLOTS[0])
        self.game_mode = tk.BooleanVar(master=window, value=settings.get('game_mode') is True)
        self.popup_interactive = settings.get('popup_click_through') is not True
        self.last_capture_bounds = None
        self.capture_window = None
        self.capture_profile = ''
        self.last_popup_bounds = None
        self.request_capture_bounds = None
        self.popup_hide_job = None
        self.last_completed = None
        self.last_target = None
        self.recent_captures = deque(maxlen=8)
        self.popup_text = None
        self.active_popup_options = self.popup_options
        self.last_image = None
        self.ocr_job = None
        self.ocr_capture_pending = False
        self.region_watcher = None
        self.last_watched_text = ''
        self.active_watched_text = None
        self.pending_game_frame = None
        self.cancel_event = None
        self.overlay_keys = self.read_overlay_keys(settings.get('overlay_keys'))
        self.registered_overlay_keys = {}
        self.overlay_keys_window = None
        self.needs_model = check_model and find_model(self.translator.folder, self.model_id) is None
        self.model_cancel = Event()
        self.model_downloading = False
        self.recognizer = None
        self.ocr_cache = OrderedDict()
        self.recognition_lock = Lock()
        self.messages = Queue()
        self.partial_lock = Lock()
        self.pending_partial = None
        self.busy = False
        self.capturing = False
        self.capture_job = None
        self.repeat_capture_job = None
        self.selection = None
        self.popup = None
        self.settings_path = Path(settings_path)
        self.shortcut, self.theme = load_preferences(settings_path)
        self.load_desktop(settings)
        if self.shortcut == STANDARD_COPY:
            self.shortcut = DEFAULT_HOTKEY
        self.source_language = load_source_language(settings_path)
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
        self.update_package = None
        self.update_download = None
        self.update_process = None
        self.update_job = None
        self.update_check_running = False
        self.manual_update_check = False
        self.update_check_status = tk.StringVar(master=window)
        self.auto_translate = settings.get('auto_translate') is not False
        self.auto_job = None
        self.typed_request = None
        self.translate_when_ready = False
        self.settings_window = None
        self.language_menu = None
        recent = settings.get('recent_languages', [])
        self.recent_languages = [c for c in recent if isinstance(c, str) and c in TARGET_OPTIONS][:5] \
            if isinstance(recent, list) else []
        self.tools_window = None
        positions = settings.get('dialog_positions')
        self.dialog_positions = {}
        if isinstance(positions, dict):
            self.dialog_positions = {key: tuple(value) for key, value in positions.items()
                                     if self.is_dialog_position(value)}
        position = settings.get('settings_window_position')
        if self.is_dialog_position(position):
            self.dialog_positions['settings'] = tuple(position)
        self.hotkey_id = HOTKEY_ID
        self.hotkey = False
        self.status = tk.StringVar()
        window.title(APP_NAME)
        window.iconbitmap(default=str(APP_ICON))
        window.geometry('1020x610')
        window.minsize(560, 490)
        window.protocol('WM_DELETE_WINDOW', self.hide_to_tray)
        self.style = ttk.Style(window)
        self.style.theme_use('clam')
        self.style.layout('Switch.TCheckbutton', [('Checkbutton.focus', {'sticky': 'nswe', 'children': [
            ('Checkbutton.label', {'sticky': 'nswe'})]})])
        self.checkbox_images = {}
        self.build()
        window.bind('<Configure>', self.layout_release_notes, add='+')
        window.bind('<ButtonPress>', self.dismiss_notes_on_click, add='+')
        window.bind('<Escape>', lambda _: self.close_release_notes(), add='+')
        window.update_idletasks()
        self.apply_theme()
        install_focus_cues(window, self.style)
        self.pending_capture = False
        self.handle = USER32.GetAncestor(window.winfo_id(), 2)
        self.tray = TrayIcon(self.handle, APP_NAME, APP_ICON)
        self.tray_maximized = False
        self.tray_retry_job = None
        self.new_window_proc = WNDPROC(self.window_message)
        pointer = ctypes.cast(self.new_window_proc, ctypes.c_void_p)
        self.old_window_proc = USER32.SetWindowLongPtrW(self.handle, -4, pointer)
        if self.old_window_proc:
            SHELL32.DragAcceptFiles(self.handle, True)
        self.copy_shortcut = CopyShortcut(
            lambda foreground, sequence, point: self.messages.put(('double-copy', (foreground, sequence, point)))
        )
        self.clipboard_job = None
        self.hotkey = self.register_hotkey(self.hotkey_id, self.shortcut)
        hotkey_error = ctypes.get_last_error()
        self.register_overlay_keys(self.overlay_keys, startup=True)
        if self.hotkey:
            self.status.set(f'Готов к захвату · {self.shortcut.label}')
        else:
            self.status.set(self.hotkey_error(self.shortcut, hotkey_error))
        self.poll_job = window.after(25, self.poll)
        if self.update_notifications:
            self.update_job = window.after(3000, self.start_update_check)
        if start_in_tray:
            self.register_startup_tray_icon()
        if self.needs_model:
            self.window.after_idle(self.start_model_download)
        elif self.preload and check_model and not (start_in_tray and self.unload_tray):
            self.warm_engine()
        self.idle_job = window.after(3000, self.check_idle)

    def apply_theme(self):
        palette = self.palette = PALETTES[self.theme]
        bg, fg, surface, border = (palette[key] for key in ('background', 'text', 'surface', 'border'))
        control, hover, muted, accent = (palette[key] for key in ('control', 'hover', 'muted', 'accent'))
        self.window.configure(background=bg)
        self.theme_titlebar(self.window)
        if self.settings_window is not None:
            self.settings_window.configure(background=bg)
            self.theme_titlebar(self.settings_window)
        if self.tools_window is not None and self.tools_window.winfo_exists():
            self.tools_window.configure(background=border)
        self.style.configure('TFrame', background=bg)
        self.style.configure('TLabel', background=bg, foreground=fg, font=('Segoe UI', 10))
        self.style.configure('Title.TLabel', font=('Segoe UI Semibold', 17))
        self.style.configure('TButton', background=control, foreground=fg, bordercolor=border,
                             lightcolor=control, darkcolor=control, focuscolor=accent,
                             font=('Segoe UI', 10), padding=(12, 8))
        self.style.map('TButton', background=[('active', hover)], foreground=[('disabled', muted)])
        self.style.configure('TMenubutton', background=control, foreground=fg, arrowcolor=fg,
                             bordercolor=border, lightcolor=control, darkcolor=control,
                             font=('Segoe UI', 10), padding=(10, 8))
        self.style.map('TMenubutton', background=[('active', hover)])
        self.style.configure('TSpinbox', fieldbackground=surface, foreground=fg, arrowcolor=fg,
                             background=control, bordercolor=border, lightcolor=surface, darkcolor=surface)
        self.style.configure('Accent.TButton', background=accent, foreground='white',
                             bordercolor=accent, lightcolor=accent, darkcolor=accent, focuscolor='white')
        self.style.map('Accent.TButton', background=[('disabled', control), ('active', palette['pressed'])],
                       foreground=[('disabled', muted)])
        self.style.layout('Section.TButton', [('Button.padding', {'sticky': 'nswe', 'children': [
            ('Button.label', {'sticky': 'nswe'})]})])
        highlight = '#61e5c1' if self.theme == 'dark' else accent
        self.style.configure('Section.TButton', background=bg, foreground=muted,
                             padding=(7, 7), font=('Segoe UI Semibold', 10))
        self.style.map('Section.TButton', background=[('active', bg)],
                       foreground=[('selected', highlight), ('active', fg)])
        self.style.map('Switch.TCheckbutton', background=[('active', bg)])
        self.style.configure('Hint.TLabel', foreground=muted, font=('Segoe UI', 9))
        if self.settings_window is not None:
            self.settings_window.tabs.refresh()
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
        self.style.configure('TCheckbutton', background=bg, foreground=fg,
                             focuscolor=muted, font=('Segoe UI', 10))
        self.style.map('TCheckbutton', background=[('active', hover)],
                       foreground=[('disabled', muted)])
        self.update_checkbox_images(palette)
        self.toolbar_icons()
        self.style_buttons()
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
        self.empty_result.configure(background=surface, foreground=muted)
        self.update_bell()
        if self.notes_window is not None:
            self.notes_window.configure(background=border)
            self.notes_text.configure(background=surface, foreground=fg,
                                      selectbackground=accent, selectforeground='white')

    def update_checkbox_images(self, palette):
        create = not self.checkbox_images
        scale = self.window.winfo_fpixels('1i') / 96
        size = (round(22 * scale), round(15 * scale))
        for state, checked, disabled in (
                ('normal', False, False), ('selected', True, False),
                ('disabled', False, True), ('disabled_selected', True, True)):
            image = Image.new('RGBA', (66, 45))
            draw = ImageDraw.Draw(image)
            fill = palette['control'] if checked and not disabled else palette['surface']
            border = palette['muted'] if checked and not disabled else palette['border']
            draw.rounded_rectangle((2, 2, 42, 42), radius=8, fill=fill, outline=border, width=3)
            if checked:
                draw.line((12, 22, 19, 29, 32, 15), fill=palette['muted' if disabled else 'text'],
                          width=4, joint='curve')
            image = image.resize(size, Image.Resampling.LANCZOS)
            if create:
                self.checkbox_images[state] = ImageTk.PhotoImage(image, master=self.window)
            else:
                self.checkbox_images[state].paste(image)
        if create:
            images = self.checkbox_images
            element = 'EZ.Checkbutton.indicator'
            self.style.element_create(element, 'image', images['normal'],
                                      ('disabled', 'selected', images['disabled_selected']),
                                      ('disabled', images['disabled']), ('selected', images['selected']))
            layout = self.style.layout('TCheckbutton')
            elements = layout[0][1]['children']
            elements[0] = (element, elements[0][1])
            self.style.layout('TCheckbutton', layout)

    def theme_titlebar(self, window):
        handle = USER32.GetAncestor(window.winfo_id(), 2)
        dark = wintypes.BOOL(self.theme == 'dark')
        DWM.DwmSetWindowAttribute(handle, 20, ctypes.byref(dark), ctypes.sizeof(dark))

    def build(self):
        body = ttk.Frame(self.window, padding=(22, 16))
        body.pack(fill='both', expand=True)
        body.columnconfigure((0, 2), weight=1, uniform='editor')
        body.rowconfigure(3, weight=1)
        header = ttk.Frame(body)
        header.grid(row=0, column=0, columnspan=3, sticky='ew')
        title = ttk.Label(header, text=APP_NAME, style='Title.TLabel')
        title.pack(side='left')
        navigation = ttk.Frame(header)
        navigation.pack(side='right')
        ttk.Button(navigation, text='История', command=self.show_translation_history, width=0).pack(side='left')
        self.game_button = ttk.Button(navigation, text='В играх', command=self.open_tools, width=0)
        self.game_button.pack(side='left', padx=6)
        navigation.bind('<Configure>', self.align_tools)
        self.game_button.bind('<Configure>', self.align_tools)
        self.window.bind('<Escape>', lambda _: self.close_tools(), add='+')
        self.window.bind('<FocusOut>', self.check_tools_focus, add='+')
        ttk.Button(navigation, text='Настройки', command=self.open_settings, width=0).pack(side='left')
        toolbar = ttk.Frame(body)
        toolbar.grid(row=1, column=0, columnspan=3, sticky='w', pady=(13, 16))
        self.capture_button = ttk.Button(toolbar, text='Выделить область', style='Accent.TButton', command=self.capture)
        self.capture_button.pack(side='left', padx=(0, 8))
        self.file_button = ttk.Button(toolbar, text='Открыть картинку', command=self.open_image)
        self.file_button.pack(side='left')
        ttk.Button(toolbar, text='Как пользоваться', command=self.guide, width=0).pack(side='left', padx=8)
        self.model_button = ttk.Button(toolbar, text='Загрузка модели…', command=self.start_model_download,
                                       state='disabled')
        if self.needs_model:
            self.model_button.pack(side='left', padx=(8, 0))
        source_header = ttk.Frame(body)
        source_header.grid(row=2, column=0, sticky='w', pady=(0, 5))
        self.detected = ttk.Label(source_header, text='Язык оригинала')
        self.detected.pack(side='left', padx=(0, 8))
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
        attach_picker(self, self.language_picker, LANGUAGE_OPTIONS)
        attach_picker(self, self.target_picker, TARGET_CHOICES)
        self.source = self.editor(body, 0)
        self.source_hint = tk.Label(
            self.source, text='Введи текст или вставь картинку.\nДля перевода выделенного текста нажми Ctrl+C+C.', font=('Segoe UI', 11),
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
        self.output.configure(state='disabled', undo=False)
        self.empty_result = tk.Label(self.output, text='Здесь появится перевод', font=('Segoe UI', 11),
                                     borderwidth=0, padx=0, pady=0)
        self.empty_result.place(x=13, y=12)
        self.output.bind('<<Modified>>', self.result_changed)
        source_actions = ttk.Frame(body)
        source_actions.grid(row=4, column=0, sticky='w', pady=(12, 0))
        self.translate_button = ttk.Button(source_actions, text='Перевести текст', command=self.translate_text)
        self.translate_button.pack(side='left')
        self.stop_button = ttk.Button(source_actions, text='Стоп', command=self.stop_translation,
                                      state='disabled', width=0)
        self.stop_button.pack(side='left', padx=5)
        self.clear_button = ttk.Button(source_actions, text='Очистить', width=0, command=self.clear_fields)
        self.clear_button.pack(side='left')
        result_actions = ttk.Frame(body)
        result_actions.grid(row=4, column=2, sticky='e', pady=(12, 0))
        ttk.Button(result_actions, text='Копировать', command=self.copy, width=0).pack(side='left')
        ttk.Button(result_actions, text='Озвучить', command=self.speak_translation, width=0).pack(side='left', padx=5)
        self.original_button = ttk.Button(result_actions, text='Показать оригинал',
                                          command=self.compare_translation, state='disabled', width=0)
        self.original_button.pack(side='left')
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

        self.responsive(body, title, source_header, target_header, source_actions, result_actions, footer)

    def open_tools(self):
        if self.tools_window is not None:
            self.close_tools()
            return
        self.close_release_notes()
        self.tools_window = ToolsPanel(self)
        self.tools_window.update_idletasks()
        self.align_tools()
        self.tools_window.mode.focus_set()

    def check_tools_focus(self, event):
        if self.language_menu is not None:
            self.window.after_idle(self.check_language_focus, self.language_menu)
        menu = self.tools_window
        if menu is None:
            return

        def check():
            if self.tools_window is menu:
                focus = self.window.focus_get()
                if focus is not self.game_button and not str(focus).startswith(f'{menu}.'):
                    self.close_tools()
        self.window.after_idle(check)

    def check_language_focus(self, menu):
        if self.language_menu is menu and not str(self.window.focus_get()).startswith(f'{menu}.'):
            menu.close()

    def align_tools(self, _event=None):
        if self.tools_window is not None:
            self.tools_window.align()

    def close_tools(self):
        if self.tools_window is not None:
            panel, self.tools_window = self.tools_window, None
            if str(self.window.focus_get()).startswith(f'{panel}.'):
                self.game_button.focus_set()
            panel.destroy()

    def update_original_button(self):
        ready = (not self.busy and self.last_image is not None
                 and bool(self.output.get('1.0', 'end-1c').strip()))
        self.original_button.configure(state='normal' if ready else 'disabled')

    def toggle_game_mode(self):
        self.game_mode.set(not self.game_mode.get())
        self.save_game_mode()

    def refresh_overlay_controls(self):
        if self.tools_window is not None and self.tools_window.winfo_exists():
            self.tools_window.refresh_game()

    def save_game_mode(self):
        if not self.game_mode.get() and self.region_watcher is not None:
            self.toggle_game_watch()
        self.close_popup()
        try:
            save_settings(self.settings_path, {'game_mode': self.game_mode.get()})
        except OSError as error:
            self.status.set(f'Не удалось сохранить игровой режим. {error}')
        self.refresh_overlay_controls()

    @staticmethod
    def parse_popup_options(value):
        data = value if isinstance(value, dict) else {}
        choice = data.get
        font_size = choice('font_size', 12)
        opacity = choice('opacity', 1.0)
        width = choice('width', 520)
        seconds = choice('seconds', 0)
        place = choice('placement', 'selection')
        return {
            'font_size': font_size if type(font_size) is int and 9 <= font_size <= 32 else 12,
            'opacity': opacity if type(opacity) in (float, int) and 0.35 <= opacity <= 1 else 1.0,
            'width': width if type(width) is int and 240 <= width <= 900 else 520,
            'seconds': seconds if type(seconds) is int and 0 <= seconds <= 120 else 0,
            'placement': place if place in ('selection', 'top', 'bottom', 'top-left', 'top-right',
                                             'bottom-left', 'bottom-right') else 'selection',
        }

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
        return self.available_update is not None and self.available_update != self.seen_update

    def sync_update_controls(self):
        version = self.available_update
        if version:
            self.update_button.configure(text=f'Доступно обновление {version}')
            self.update_button.pack(side='right', padx=(0, 6))
        else:
            self.update_button.pack_forget()
        self.status_label.configure(wraplength=360 if version else 500)
        if self.notes_window is not None:
            self.check_update_button.configure(state='disabled' if self.manual_update_check else 'normal')
            if self.update_check_status.get():
                self.update_check_label.pack(anchor='w', before=self.notes_text.master)
            else:
                self.update_check_label.pack_forget()
            if version:
                text = 'Скачать и установить' if self.update_package else 'Открыть GitHub'
                self.release_button.configure(text=f'Обновление {version} · {text}')
                self.release_button.pack(fill='x', pady=(0, 5), before=self.notes_text.master)
            else:
                self.release_button.pack_forget()
        self.update_bell()

    def start_update_check(self):
        self.update_job = None
        if self.update_notifications:
            self.request_update_check()
            self.update_job = self.window.after(CHECK_INTERVAL_MS, self.start_update_check)

    def request_update_check(self, *, manual=False):
        if manual:
            self.manual_update_check = True
            self.update_check_status.set('Проверяю обновления…')
            self.sync_update_controls()
        if not self.update_check_running:
            self.update_check_running = True
            Thread(target=self.fetch_update, daemon=True).start()

    def fetch_update(self):
        try:
            offer = check_for_update(VERSION)
        except RuntimeError as error:
            self.messages.put(('online-update', (None, str(error))))
        else:
            self.messages.put(('online-update', (offer, None)))

    def set_update_notifications(self, enabled):
        self.update_notifications = enabled
        if self.update_job is not None:
            self.window.after_cancel(self.update_job)
            self.update_job = None
        if enabled:
            self.update_job = self.window.after(300, self.start_update_check)
        elif not self.manual_update_check:
            self.available_update = None
            self.update_package = None
            self.update_check_status.set('')
        self.sync_update_controls()

    def receive_update(self, offer, error=None):
        manual = self.manual_update_check
        self.manual_update_check = self.update_check_running = False
        if not (manual or self.update_notifications):
            return
        if manual:
            self.update_check_status.set(error or ('' if offer else 'У тебя последняя версия.'))
        elif offer:
            self.update_check_status.set('')
        version = offer.version if offer else None
        if not error:
            self.available_update = version
            self.update_package = offer.package if offer and portable_build(ROOT) else None
        if (not (manual or error) and self.update_unread() and self.window.state() in ('withdrawn', 'iconic')
                and version != self.announced_update
                and self.tray.notify(APP_NAME, f'Доступна версия {version}. Нажми, чтобы посмотреть обновление.')):
            self.announced_update = version
            try:
                save_settings(self.settings_path, {'announced_online_update': version})
            except OSError:
                pass
        self.sync_update_controls()

    def show_update_offer(self):
        if self.available_update and self.notes_window is None:
            self.open_release_notes()

    def open_update_release(self):
        if self.update_package:
            self.begin_update_download()
        elif url := release_url(self.available_update):
            webbrowser.open(url)

    def begin_update_download(self):
        if self.update_download is not None:
            return
        self.close_release_notes()
        if self.resources_busy() or self.capturing:
            messagebox.showinfo(APP_NAME, 'Дождись завершения текущей задачи и попробуй снова.', parent=self.window)
            return
        version, package = self.available_update, self.update_package
        size = package.size + sum(c.size for c in package.components)
        names = ', '.join(['код', *(c.name for c in package.components)])
        trust = ('Подпись издателя проверена.' if package.signed else
                 'Подписи издателя нет. SHA-256 берётся с GitHub. Продолжай, только если доверяешь репозиторию.')
        if not messagebox.askyesno(
                APP_NAME, f'Скачать и установить версию {version}?\n'
                f'Состав — {names} ({size / 1e6:.2f} МБ).\n{trust}\n'
                'После загрузки программа перезапустится. Настройки, история и модель сохранятся.',
                default=messagebox.NO,
                parent=self.window):
            return
        dialog = tk.Toplevel(self.window)
        dialog.title(f'Обновление {version}')
        dialog.transient(self.window)
        dialog.resizable(False, False)
        frame = ttk.Frame(dialog, padding=16)
        frame.pack(fill='both', expand=True)
        ttk.Label(frame, text='Скачиваю и проверяю обновление…').pack(anchor='w')
        progress = ttk.Progressbar(frame, length=280, maximum=100)
        progress.pack(fill='x', pady=(8, 12))
        cancelled = Event()
        cancel = ttk.Button(frame, text='Отмена', command=cancelled.set)
        cancel.pack(anchor='e')
        dialog.protocol('WM_DELETE_WINDOW', cancelled.set)
        dialog.bind('<Escape>', lambda event: cancelled.set())
        dialog.wait_visibility()
        dialog.grab_set()
        cancel.focus_set()
        self.update_download = (dialog, progress, cancelled)
        Thread(target=self.download_update, args=(package, cancelled), daemon=True).start()

    def download_update(self, package, cancelled):
        try:
            stage = prepare_patch(ROOT, package, cancelled,
                                  lambda percent: self.messages.put(('update-progress', percent)))
        except Exception as error:
            self.messages.put(('update-ready', (None, str(error))))
        else:
            self.messages.put(('update-ready', (stage, None)))

    def finish_update_download(self, stage, error):
        dialog, _, cancelled = self.update_download
        dialog.destroy()
        self.update_download = None
        if cancelled.is_set():
            if stage is not None:
                shutil.rmtree(stage, ignore_errors=True)
            return False
        if stage is not None:
            try:
                if self.resources_busy() or self.capturing:
                    raise RuntimeError('Дождись завершения текущей задачи и попробуй снова.')
                self.update_process = start_installer(ROOT, stage)
            except (OSError, RuntimeError) as failure:
                error = str(failure)
            else:
                self.close()
                return True
            shutil.rmtree(stage, ignore_errors=True)
        if error:
            messagebox.showerror(APP_NAME, f'Не удалось подготовить обновление.\n{error}', parent=self.window)
        return False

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
        self.check_update_button = ttk.Button(frame, text='Проверить обновления',
                                              command=lambda: self.request_update_check(manual=True))
        self.check_update_button.pack(fill='x', pady=(0, 4))
        self.update_check_label = ttk.Label(frame, textvariable=self.update_check_status)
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
        languages = self.language_menu
        if languages is not None and widget is not languages and not str(widget).startswith(f'{languages}.'):
            languages.close()
        menu = self.tools_window
        if menu is not None and widget not in (menu, self.game_button) and not str(widget).startswith(f'{menu}.'):
            self.close_tools()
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

    def result_changed(self, _event):
        if self.output.edit_modified():
            self.output.edit_modified(False)
            if self.output.compare('1.0', '==', 'end-1c'):
                self.empty_result.place(x=13, y=12)
            else:
                self.empty_result.place_forget()

    def update_source_hint(self):
        if self.source.compare('1.0', '==', 'end-1c'):
            self.source_hint.place(x=13, y=12)
        else:
            self.source_hint.place_forget()

    def set_source_text(self, text):
        self.replace(self.source, text)
        self.source.edit_modified(False)
        self.update_source_hint()

    def mark_uncertain_source(self, segments):
        self.source.tag_configure('ocr_uncertain', underline=True,
                                  foreground='#ffca70' if self.theme == 'dark' else '#8a4600')
        cursor = '1.0'
        for segment in segments:
            position = self.source.search(segment, cursor, stopindex='end')
            if position:
                cursor = self.source.index(f'{position}+{len(segment)}c')
                self.source.tag_add('ocr_uncertain', position, cursor)

    def source_changed(self, _event):
        if self.source.edit_modified():
            self.source.edit_modified(False)
            self.update_source_hint()
            if self.typed_request is not None and self.editor_text() != self.typed_request:
                self.cancel_event.set()
            self.schedule_auto_translation()

    def remember_language(self, code):
        if code != AUTO:
            self.recent_languages = [code] + [c for c in self.recent_languages if c != code][:4]
        return self.recent_languages

    def select_source_language(self, _event):
        chosen = tuple(LANGUAGE_OPTIONS)[self.language_picker.current()]
        try:
            save_settings(self.settings_path, {'source_language': chosen,
                                               'recent_languages': self.remember_language(chosen)})
        except OSError as error:
            self.status.set(f'Не удалось сохранить язык оригинала. {error}')
        self.detected.configure(text='Язык оригинала')
        self.source_language = chosen
        self.schedule_auto_translation()

    def select_target_language(self, _event):
        self.target_language = tuple(TARGET_CHOICES)[self.target_picker.current()]
        try:
            save_settings(self.settings_path, {'target_language': self.target_language,
                                               'recent_languages': self.remember_language(self.target_language)})
        except OSError as error:
            self.status.set(f'Не удалось сохранить язык перевода. {error}')
        self.schedule_auto_translation()

    def swap_translation(self):
        if self.busy or self.capturing:
            return
        self.cancel_auto_translation()
        original = self.source.get('1.0', 'end-1c')
        translated = self.output.get('1.0', 'end-1c')
        detected = None
        if self.last_translation and original.strip() == self.last_translation[0]:
            detected = self.last_translation[1]
        source, target = resolve_direction(self.source_language, self.target_language, original, detected)
        if source == AUTO:
            source = 'en' if target == 'ru' else 'ru'
        self.detected.configure(text='Язык оригинала')
        self.source_language, self.target_language = target, source
        self.language_picker.current(tuple(LANGUAGE_OPTIONS).index(target))
        self.target_picker.current(tuple(TARGET_CHOICES).index(source))
        if translated:
            self.set_source_text(translated)
            self.replace(self.output, original, readonly=True)
        self.last_translation = None
        self.last_image = None
        self.update_original_button()
        self.status.set(f'Языки поменялись местами{self.translation_label(target, source)}.')
        try:
            save_settings(self.settings_path, {'source_language': target, 'target_language': source})
        except OSError as error:
            self.status.set(f'Не удалось сохранить языки. {error}')

    def editor(self, parent, column):
        frame = ttk.Frame(parent)
        frame.grid(row=3, column=column, sticky='nsew')
        widget = tk.Text(frame, wrap='word', font=('Segoe UI', self.text_size), width=10, height=3,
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

    def apply_preferences(self, shortcut, theme, auto_translate=None, update_notifications=None, *, store_history=None, desktop=None):
        if shortcut == STANDARD_COPY:
            raise ValueError('Ctrl+C используется для копирования. Для захвата выбери другое сочетание.')
        changing_options = (desktop is not None or auto_translate not in (None, self.auto_translate)
                            or update_notifications not in (None, self.update_notifications)
                            or store_history not in (None, self.store_history))
        if shortcut == self.shortcut and theme == self.theme and self.hotkey and not changing_options:
            return
        identifier = None
        if shortcut != self.shortcut or (not self.hotkey and theme == self.theme and not changing_options):
            identifier = 3 - self.hotkey_id if self.hotkey else self.hotkey_id
            if not self.register_hotkey(identifier, shortcut):
                raise ValueError(self.hotkey_error(shortcut, ctypes.get_last_error()))
        try:
            save_preferences(self.settings_path, shortcut, theme, auto_translate=auto_translate,
                             update_notifications=update_notifications, store_history=store_history, desktop=desktop)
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
        if store_history is not None:
            self.store_history = store_history

    def open_settings(self, *, page=0):
        if self.settings_window is not None:
            self.settings_window.lift()
            self.settings_window.tabs.select(page)
            return
        dialog = tk.Toplevel(self.window)
        self.settings_window = dialog
        dialog.attributes('-alpha', 0)
        dialog.title('Настройки')
        dialog.transient(self.window)
        dialog.resizable(False, False)
        dialog.configure(background=PALETTES[self.theme]['background'])
        shell = ttk.Frame(dialog, padding=18)
        shell.pack(fill='both', expand=True)
        tabs = dialog.tabs = SettingsTabs(shell, self, ('Перевод', 'Внешний вид', 'Клавиши', 'Инструменты'))
        tabs.pack(fill='both', expand=True)
        general, appearance, frame, extra = tabs.pages
        dialog.bind('<Control-Tab>', lambda _: tabs.select(tabs.current + 1))
        dialog.bind('<Control-Shift-Tab>', lambda _: tabs.select(tabs.current - 1))
        ttk.Label(frame, text='Горячая клавиша для выделения области').pack(anchor='w')
        ttk.Label(frame, text='Нажми сочетание с Ctrl, Alt или Shift в поле ниже.').pack(anchor='w', pady=(4, 10))
        candidate = self.shortcut
        label = tk.StringVar(value=candidate.label)
        field = ttk.Entry(frame, textvariable=label, state='readonly', width=34, font=('Segoe UI', 12))
        field.pack(fill='x')
        feedback = tk.StringVar()
        ttk.Label(shell, textvariable=feedback, wraplength=445).pack(anchor='w', fill='x', pady=(7, 9))
        ttk.Label(appearance, text='Тема оформления').pack(anchor='w')
        themes = ttk.Frame(appearance)
        themes.pack(anchor='w', pady=(5, 16))
        theme = tk.StringVar(value='system' if self.follow_windows else self.theme)
        ttk.Radiobutton(themes, text='Светлая', variable=theme, value='light').pack(side='left', padx=(0, 16))
        ttk.Radiobutton(themes, text='Тёмная', variable=theme, value='dark').pack(side='left')
        ttk.Radiobutton(themes, text='Как в Windows', variable=theme, value='system').pack(side='left', padx=14)
        motion = tk.BooleanVar(value=self.motion)
        tabs.switch(appearance, text='Анимации окон и кнопок', variable=motion).pack(anchor='w')
        ttk.Label(appearance, style='Hint.TLabel', text='Учитывается системная настройка анимаций.').pack(anchor='w', pady=6)
        font_size = tk.StringVar(value=str(self.text_size))
        ttk.Label(appearance, text='Размер текста оригинала и перевода').pack(anchor='w', pady=6)
        ttk.Combobox(appearance, state='readonly', values=(11, 12, 14, 16, 18, 20),
                     textvariable=font_size, width=8).pack(anchor='w')
        sample = tk.Label(appearance, text='Пример перевода', padx=12, pady=6)
        sample.pack(fill='x', pady=(10, 0))

        def preview(*_):
            selected = system_theme(self.theme) if theme.get() == 'system' else theme.get()
            palette = PALETTES[selected]
            sample.configure(font=('Segoe UI', int(font_size.get())), background=palette['surface'],
                             foreground=palette['text'])
        theme.trace_add('write', preview)
        font_size.trace_add('write', preview)
        preview()
        auto_translate = tk.BooleanVar(value=self.auto_translate)
        tabs.switch(general, text='Переводить после паузы при вводе',
                        variable=auto_translate).pack(anchor='w', pady=(0, 6))
        delays = {f'{ms / 1000:g} с'.replace('.', ','): ms for ms in (300, 500, 1000, 1500, 2000, 3000)}
        delay = ttk.Combobox(general, values=list(delays), state='readonly', width=10)
        delay.current(list(delays.values()).index(self.delay))
        delay.pack(anchor='w', padx=(43, 0), pady=(0, 16))
        copy = tk.BooleanVar(value=self.auto_copy)
        tabs.switch(general, text='Копировать результат из главного окна', variable=copy).pack(anchor='w')
        ttk.Label(general, style='Hint.TLabel', text='Заменяет содержимое буфера обмена.').pack(anchor='w', padx=(43, 0), pady=(2, 16))
        try:
            startup = autostart.enabled(ROOT)
        except (OSError, ValueError) as error:
            startup = None
            feedback.set(f'Автозапуск недоступен. {error}')
        start_tray = tk.BooleanVar(value=bool(startup))
        switch = tabs.switch(extra, text='Запускать в трее при входе в Windows', variable=start_tray)
        switch.pack(anchor='w', pady=(0, 6))
        if startup is None:
            switch.state(['disabled'])
        update_notifications = tk.BooleanVar(value=self.update_notifications)
        tabs.switch(extra, text='Уведомлять об обновлениях',
                        variable=update_notifications).pack(anchor='w', pady=(0, 6))
        store_history = tk.BooleanVar(value=self.store_history)
        tabs.switch(general, text='Сохранять историю на этом компьютере',
                        variable=store_history).pack(anchor='w', pady=(0, 12))

        ttk.Label(extra, text='Дополнительно — устройство, распознавание, стиль и голос.').pack(anchor='w')
        ttk.Label(extra, text=f'EZ Capture Translator   ·   {VERSION}').pack(anchor='w', pady=10)
        ttk.Label(frame, text='Двойное Ctrl+C переводит выделение в другой программе.').pack(anchor='w')
        ttk.Button(frame, padding=(10, 4), width=0, text='Клавиши для игр…', command=lambda: self.edit_game_hotkeys(dialog)).pack(anchor='w', pady=8)
        ttk.Button(extra, padding=(10, 4), width=0, text='Дополнительно…',
                   command=lambda: self.open_advanced_settings(parent=dialog)).pack(anchor='w')

        ttk.Button(extra, padding=(10, 4), width=0, text='Модели перевода…',
                   command=lambda: open_model_manager(self, dialog)).pack(anchor='w', pady=(6, 0))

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
                chosen_theme = system_theme(self.theme) if theme.get() == 'system' else theme.get()
                options = dict(animations=motion.get(), follow_windows=theme.get() == 'system',
                               delay_ms=delays[delay.get()], text_size=int(font_size.get()), auto_copy=copy.get())
                self.apply_preferences(candidate, chosen_theme, auto_translate.get(), update_notifications.get(),
                                       store_history=store_history.get(), desktop=options)
                if startup is not None and start_tray.get() != startup:
                    autostart.set_enabled(ROOT, start_tray.get())
                self.load_desktop(options)
                if self.auto_job is not None:
                    self.schedule_auto_translation()
                for widget in (self.source, self.output):
                    widget.configure(font=('Segoe UI', self.text_size))
            except (OSError, ValueError) as error:
                feedback.set(str(error))
            else:
                dismiss()

        def defaults():
            page = tabs.current
            if page == 0:
                auto_translate.set(True)
                delay.current(2)
                copy.set(False)
                store_history.set(False)
            elif page == 1:
                theme.set('system')
                font_size.set('12')
                motion.set(True)
            elif page == 2:
                choose(DEFAULT_HOTKEY)
            else:
                update_notifications.set(True)
                start_tray.set(False)

        actions = ttk.Frame(shell)
        actions.pack(fill='x')
        ttk.Button(actions, padding=(10, 4), width=0, text='Сбросить вкладку', command=defaults).pack(side='left')
        ttk.Button(actions, padding=(10, 4), width=0, text='Сохранить', style='Accent.TButton', command=apply).pack(side='right')
        ttk.Button(actions, padding=(10, 4), width=0, text='Отмена', command=dismiss).pack(side='right', padx=6)
        field.bind('<KeyPress>', record)
        dialog.bind('<Escape>', lambda _: dismiss())
        dialog.protocol('WM_DELETE_WINDOW', dismiss)
        self.remember_dialog_position(dialog, 'settings')
        dialog.grab_set()
        tabs.select(page)
        if page == 2:
            field.focus_set()

    @staticmethod
    def is_dialog_position(value):
        return (isinstance(value, list) and len(value) == 2
                and all(type(coordinate) is int and -(2 ** 30) < coordinate < 2 ** 30 for coordinate in value))

    def remember_dialog_position(self, dialog, key):
        if getattr(dialog, 'tracks_position', False):
            return
        dialog.tracks_position = True
        dialog.attributes('-alpha', 0)
        dialog.update_idletasks()
        self.place_dialog(dialog, self.dialog_positions.get(key))
        self.theme_titlebar(dialog)
        self.reveal(dialog)
        handle = USER32.GetAncestor(dialog.winfo_id(), 2)

        def query_position():
            rect = wintypes.RECT()
            if not USER32.IsIconic(handle) and USER32.GetWindowRect(handle, ctypes.byref(rect)):
                return rect.left, rect.top
            return None

        last_position = query_position()

        def track(event):
            nonlocal handle, last_position
            if event.widget is dialog and dialog.state() == 'normal':
                handle = USER32.GetAncestor(dialog.winfo_id(), 2)
                last_position = query_position() or last_position

        def save(event):
            if event.widget is not dialog:
                return
            position = query_position() or last_position
            if position is None or self.dialog_positions.get(key) == position:
                return
            self.dialog_positions[key] = position
            if key == 'settings':
                self.save_tool_settings({'settings_window_position': position})
            else:
                positions = {name: position for name, position in self.dialog_positions.items() if name != 'settings'}
                self.save_tool_settings({'dialog_positions': positions})

        dialog.bind('<Configure>', track, add='+')
        dialog.bind('<Destroy>', save, add='+')

    def place_dialog(self, dialog, position):
        handle = USER32.GetAncestor(dialog.winfo_id(), 2)
        rect, owner = wintypes.RECT(), wintypes.RECT()
        if not USER32.GetWindowRect(handle, ctypes.byref(rect)):
            return
        width, height = rect.right - rect.left, rect.bottom - rect.top
        if position is None:
            if not USER32.GetWindowRect(self.handle, ctypes.byref(owner)):
                return
            position = (owner.left + (owner.right - owner.left - width) // 2,
                        owner.top + (owner.bottom - owner.top - height) // 2)
        x, y = position
        left, top, right, bottom = monitor_work_area(self.window, (x, y, x + 1, y + 1))
        x = max(left, min(x, right - width))
        y = max(top, min(y, bottom - height))
        USER32.SetWindowPos(handle, None, x, y, 0, 0, 0x0015)

    def window_message(self, handle, message, wparam, lparam):
        if message == WM_DROPFILES:
            try:
                for index in range(SHELL32.DragQueryFileW(wparam, 0xFFFFFFFF, None, 0)):
                    size = SHELL32.DragQueryFileW(wparam, index, None, 0)
                    name = ctypes.create_unicode_buffer(size + 1)
                    SHELL32.DragQueryFileW(wparam, index, name, size + 1)
                    if Path(name.value).suffix.casefold() in IMAGE_SUFFIXES:
                        self.messages.put(('image-drop', name.value))
                        break
            finally:
                SHELL32.DragFinish(wparam)
            return 0
        if message == POPUP_OUTSIDE_CLICK:
            self.messages.put(('popup-outside-click', wparam))
            return 0
        if message == WM_HOTKEY and wparam == self.hotkey_id:
            self.pending_capture = self.settings_window is None and self.overlay_keys_window is None
            return 0
        if message == WM_HOTKEY and wparam in self.registered_overlay_keys:
            if self.settings_window is None and self.overlay_keys_window is None:
                self.messages.put(('overlay-command', wparam))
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

    def queue_partial(self, request, text):
        # Only the newest snapshot can be displayed during a Tk event-loop tick.
        with self.partial_lock:
            if self.pending_partial is None:
                self.messages.put(('partial', None))
            self.pending_partial = (request, text)

    def poll(self):
        if self.pending_capture:
            self.pending_capture = False
            self.capture()
        while True:
            try:
                kind, value = self.messages.get_nowait()
            except Empty:
                break
            if (kind in ('status', 'source', 'ocr-uncertain') and self.cancel_event is not None
                    and self.cancel_event.is_set()):
                continue
            if kind == 'popup-outside-click':
                if self.popup is not None and value == self.popup.handle and not self.popup.pinned:
                    self.close_popup()
                if self.notes_outside_click is not None and value == self.notes_outside_click.handle:
                    self.close_release_notes()
            elif kind == 'overlay-command':
                binding = self.registered_overlay_keys.get(value)
                if binding is not None and self.settings_window is None and self.overlay_keys_window is None:
                    getattr(self, binding[0])()
            elif kind == 'game-frame':
                self.accept_game_frame(*value)
            elif kind == 'game-text':
                self.accept_game_text(*value)
            elif kind == 'image-drop':
                self.close_popup()
                self.begin(path=value)
            elif kind == 'double-copy':
                if not (self.busy or self.capturing or self.settings_window):
                    if self.clipboard_job is not None:
                        self.window.after_cancel(self.clipboard_job)
                    self.read_copied_text(*value, deadline=monotonic() + 0.65)
            elif kind == 'tray-open':
                self.restore_from_tray()
            elif kind == 'online-update':
                self.receive_update(*value)
            elif kind == 'update-progress':
                self.update_download[1].configure(value=value)
            elif kind == 'update-ready':
                if self.finish_update_download(*value):
                    return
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
            elif kind == 'ocr-uncertain':
                self.mark_uncertain_source(value)
            elif kind == 'watch-started':
                if self.region_watcher is not None and self.cancel_event is not None and not self.cancel_event.is_set():
                    self.active_watched_text = value
                    if self.popup is None:
                        self.show_translation_popup(self.watch_popup_bounds)
            elif kind == 'model-progress':
                total = MODELS[self.model_id].size
                if value == total:
                    self.status.set('Проверяю скачанную модель…')
                else:
                    percent = value * 100 // total
                    self.status.set(f'Скачиваю модель · {percent}% · {value / 1e9:.2f} из {total / 1e9:.2f} ГБ'.replace('.', ','))
            elif kind == 'model-ready':
                self.needs_model = self.model_downloading = False
                self.model_button.pack_forget()
                self.status.set('Модель скачана. Можно переводить.')
            elif kind == 'model-error':
                self.model_downloading = False
                self.model_button.configure(text='Повторить загрузку', state='normal')
                self.status.set(f'Не удалось скачать модель. {value}' if value else 'Загрузка приостановлена.')
            elif kind == 'warmed':
                self.warming = False
                self.last_use = monotonic()
                if not self.busy:
                    self.status.set(value or self.engine_state())
            elif kind == 'status':
                self.status.set(value)
                if self.popup is not None and self.active_watched_text is None:
                    self.popup.show(value)
            elif kind == 'partial':
                with self.partial_lock:
                    request, value = self.pending_partial
                    self.pending_partial = None
                if request is not self.cancel_event:
                    continue
                if self.busy and not self.alternative_request and self.cancel_event is not None and not self.cancel_event.is_set() and (
                    self.typed_request is None or self.editor_text() == self.typed_request
                ):
                    self.update_stream(value)
                    if self.first_render is None:
                        self.first_render = monotonic() - self.request_started
                    if self.popup is not None:
                        self.popup.show(value)
            else:
                if self.cancel_event is not None and self.cancel_event.is_set():
                    kind = 'cancelled'
                submitted_text, self.typed_request = self.typed_request, None
                self.cancel_event = None
                self.active_watched_text = None
                self.set_busy(False)
                if submitted_text is not None and self.editor_text() != submitted_text:
                    manual, self.translate_when_ready = self.translate_when_ready, False
                    if manual or (self.auto_translate and self.auto_job is None):
                        if self.editor_text():
                            self.translate_text()
                    continue
                self.translate_when_ready = False
                if kind == 'skipped-frame':
                    self.status.set('Наблюдаю за игровой областью.')
                    continue
                if kind == 'cancelled':
                    if self.pending_game_frame is not None:
                        continue
                    if not self.alternative_request:
                        self.replace(self.output, '', readonly=True)
                        self.update_original_button()
                    self.status.set('Перевод остановлен.')
                    if self.popup is not None:
                        self.popup.show('Перевод остановлен.')
                    continue
                if kind == 'translation' and value[-1] == 'alternative':
                    self.replace(self.output, self.last_completed or '', readonly=True)
                    self.update_original_button()
                    self.show_alternatives(value[3], value[0])
                    self.status.set('Варианты перевода готовы.')
                    continue
                if kind == 'translation':
                    value, code, target, original, timing, image, mode = value
                    timing['total'] = monotonic() - self.request_started
                    if self.first_render is not None:
                        timing['first_token_seconds'] = self.first_render
                    if timing.get('watched'):
                        self.last_watched_text = ' '.join(original.split())
                    profile = timing.get('profile', '')
                    self.detected.configure(text=TARGET_OPTIONS.get(code, 'Язык оригинала')
                                            if self.source_language == AUTO else 'Язык оригинала')
                    self.last_image = image
                    self.last_completed = value
                    self.last_target = target
                    self.last_translation = (original, code)
                    self.replace(self.output, value, readonly=True)
                    self.update_original_button()
                    warning = f' · Проверь: {", ".join(timing["missing"][:4])}' if timing.get('missing') else ''
                    if value.endswith('\n…'):
                        warning += ' · Перевод оборван по лимиту. Раздели текст.'
                    if mode == 'vision':
                        warning += ' · Прямой перевод изображения'
                    if timing.get('auto_ocr'):
                        warning += ' · OCR для автоопределения направления'
                    if self.source.tag_ranges('ocr_uncertain'):
                        warning += ' · Сомнительный текст подчёркнут'
                    self.status.set(f'Перевод готов{self.translation_label(code, target)}.'
                                    f'{self.timing_label(timing)}{warning}')
                    if self.auto_copy and self.copy_this_request and value:
                        self.write_clipboard(value, self.status.get() + ' · Скопировано')
                    if self.store_history and mode != 'alternative':
                        try:
                            self.workspace_data.record(original, value, code, target,
                                                       profile=profile)
                        except (OSError, sqlite3.Error):
                            self.status.set('Перевод готов. Не удалось сохранить его в истории.')
                    if self.request_capture_bounds is not None:
                        entry = (self.request_capture_bounds, value, original, code, target, profile)
                        if not self.recent_captures or self.recent_captures[-1] != entry:
                            self.recent_captures.append(entry)
                else:
                    self.status.set(value)
                if self.popup is not None:
                    if kind == 'translation':
                        self.popup_text = value
                        self.popup_original = original
                    self.popup.show(value, ready=kind == 'translation')
                    if kind == 'translation':
                        self.arm_popup_hide()
        if self.pending_game_frame is not None and not (self.busy or self.capturing):
            watcher, bounds, image, recognized = self.pending_game_frame
            self.pending_game_frame = None
            if watcher is self.region_watcher and self.current_capture_bounds() == bounds:
                self.start_screen_translation(image, bounds, watched=True, recognized=recognized)
        self.poll_job = self.window.after(25, self.poll)

    @staticmethod
    def read_overlay_keys(settings):
        settings = settings if isinstance(settings, dict) else {}
        keys = {}
        for action, default in OVERLAY_HOTKEYS.items():
            saved = settings.get(action, default.label)
            try:
                keys[action] = Hotkey(*saved) if isinstance(saved, (list, tuple)) else (
                    None if saved == '' else default
                )
            except (TypeError, ValueError):
                keys[action] = default
        return keys

    def register_overlay_keys(self, keys, *, startup=False):
        current = self.registered_overlay_keys
        live_ids = {shortcut: identifier for identifier, (_, shortcut) in current.items()}
        available_ids = iter(identifier for identifier in range(14, 18) if identifier not in current)
        bindings = {}
        added = []
        used = {self.shortcut, STANDARD_COPY}
        try:
            for action, shortcut in keys.items():
                if shortcut is None:
                    continue
                if shortcut in used:
                    if startup:
                        continue
                    raise ValueError(f'{shortcut.label} уже используется. Выбери другое сочетание.')
                used.add(shortcut)
                identifier = live_ids.get(shortcut)
                if identifier is None:
                    identifier = next(available_ids)
                    if not self.register_hotkey(identifier, shortcut):
                        if startup:
                            continue
                        raise ValueError(self.hotkey_error(shortcut, ctypes.get_last_error()))
                    added.append(identifier)
                bindings[identifier] = (action, shortcut)
            if not startup:
                saved = {action: [key.modifiers, key.key] if key else '' for action, key in keys.items()}
                save_settings(self.settings_path, {'overlay_keys': saved})
        except (OSError, ValueError):
            for identifier in added:
                USER32.UnregisterHotKey(self.handle, identifier)
            raise
        for identifier in current.keys() - bindings.keys():
            USER32.UnregisterHotKey(self.handle, identifier)
        self.registered_overlay_keys = bindings
        self.overlay_keys = keys

    def register_startup_tray_icon(self):
        self.tray_retry_job = None
        if not self.tray.active and not self.tray.add():
            # Explorer may not have created the notification area yet at sign-in.
            self.tray_retry_job = self.window.after(1000, self.register_startup_tray_icon)

    def hide_to_tray(self):
        self.close_tools()
        self.close_release_notes()
        self.cancel_auto_translation()
        if not self.tray.active and not self.tray.add():
            self.window.iconify()
            self.status.set('Значок в трее недоступен. Окно свёрнуто на панель задач.')
            return
        self.tray_maximized = self.window.state() == 'zoomed'
        self.window.withdraw()
        if self.unload_tray:
            self.release_resources()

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
        self.close_tools()
        if self.busy or self.capturing or not self.model_available():
            return
        self.cancel_auto_translation()
        self.close_release_notes()
        self.close_popup()
        foreground = foreground_window()
        self.selection_window = foreground if foreground != self.handle else None
        self.capturing = True
        self.previous_state = self.window.state()
        self.window.withdraw()
        self.capture_job = self.window.after(180, self.show_selection)

    def show_selection(self):
        self.capture_job = None
        try:
            USER32.GetSystemMetrics.restype = ctypes.c_int
            origin = USER32.GetSystemMetrics(76), USER32.GetSystemMetrics(77)
            started = monotonic()
            screen = ImageGrab.grab(all_screens=True)
            self.selection_grab_seconds = monotonic() - started
            self.selection = Selection(self.window, screen, origin, self.selection_finished)
        except Exception as error:
            self.selection_finished(None)
            self.status.set(f'Не удалось захватить экран. {error}')

    def selection_finished(self, image, bounds=None):
        self.selection = None
        self.capturing = False
        if image is not None:
            self.capture_window = self.selection_window
            self.capture_profile = window_profile(self.capture_window)
            if self.previous_state != 'withdrawn':
                self.tray_maximized = self.previous_state == 'zoomed'
            if not self.tray.active:
                self.tray.add()
            self.last_capture_bounds = bounds
            self.game_relative_bounds = relative_region(bounds, client_bounds(self.capture_window))
            self.save_capture_region()
            self.region_watcher = RegionWatcher() if self.region_watcher is not None else None
            self.last_watched_text = ''
            self.start_screen_translation(image, bounds, capture_seconds=self.selection_grab_seconds)
            return
        if self.previous_state == 'withdrawn':
            return
        self.window.deiconify()
        if self.previous_state == 'iconic':
            self.window.iconify()
        elif self.previous_state == 'zoomed':
            self.window.state('zoomed')

    def close_popup(self):
        if self.popup_hide_job is not None:
            self.window.after_cancel(self.popup_hide_job)
            self.popup_hide_job = None
        if self.popup is not None:
            popup, self.popup = self.popup, None
            popup.destroy()
            if not popup.game_mode and not self.tray.active:
                self.window.deiconify()

    def show_translation_popup(self, bounds):
        self.last_popup_bounds = bounds
        self.active_popup_options = self.game_profile_options().get('popup_options', self.popup_options)
        options = {key: value for key, value in self.active_popup_options.items() if key != 'seconds'}
        self.popup = CapturePopup(self.window, bounds, PALETTES[self.theme],
                                  self.copy_popup, self.restore_from_tray, self.close_popup,
                                  game_mode=self.game_mode.get(),
                                  click_through=self.game_mode.get() and not self.popup_interactive,
                                  overlay=self.overlay, animations=self.animations,
                                  original=lambda: self.popup_original, speak=lambda: self.speak_translation(self.popup_text),
                                  **options)
        self.popup_text = None
        self.popup_original = None
        self.bind_clipboard(self.popup.text, allow_paste=False, popup=True)
        self.popup.show(self.status.get())

    def arm_popup_hide(self):
        if self.popup_hide_job is not None:
            self.window.after_cancel(self.popup_hide_job)
        seconds = self.active_popup_options['seconds']
        def hide():
            self.popup_hide_job = None
            if self.popup and not self.popup.pinned:
                self.close_popup()
        self.popup_hide_job = self.window.after(seconds * 1000, hide) if seconds else None

    def current_capture_bounds(self):
        if self.capture_window is not None and foreground_window() != self.capture_window:
            return None
        return (restore_region(getattr(self, 'game_relative_bounds', None), client_bounds(self.capture_window))
                or self.last_capture_bounds)

    def start_screen_translation(self, image, bounds, *, watched=False, recognized=None, capture_seconds=0):
        if not watched:
            self.close_popup()
        else:
            self.watch_popup_bounds = bounds
        if self.begin(image=image, watched=watched, capture_bounds=bounds, recognized=recognized,
                      capture_seconds=capture_seconds) and not watched:
            self.show_translation_popup(bounds)

    def repeat_capture(self):
        if self.busy or self.capturing or not self.model_available():
            return
        bounds = self.current_capture_bounds() or self.restore_saved_region(foreground_window())
        if not bounds:
            self.status.set('Открой окно игры и сначала выдели область.')
            return
        self.close_popup()
        try:
            started = monotonic()
            image = ImageGrab.grab(bbox=bounds, all_screens=True)
            self.start_screen_translation(image, bounds, capture_seconds=monotonic() - started)
        except OSError as error:
            self.status.set(f'Не удалось захватить область. {error}')

    def repeat_capture_from_tools(self):
        if self.repeat_capture_job is not None:
            self.window.after_cancel(self.repeat_capture_job)
            self.repeat_capture_job = None
        if not (self.capture_window and client_bounds(self.capture_window)
                and (self.last_capture_bounds or self.restore_saved_region(self.capture_window))):
            self.status.set(f'Сначала нажми {self.shortcut.label} в игре и выдели текст.')
            return
        self.status.set('Вернись в игру, чтобы повторить захват выбранной области.')
        self.wait_to_repeat_capture(self.capture_window, monotonic() + 15)

    def wait_to_repeat_capture(self, handle, deadline):
        self.repeat_capture_job = None
        if self.capture_window != handle or monotonic() >= deadline:
            self.status.set('Повтор захвата отменён. Попробуй снова из окна игры.')
        elif foreground_window() == handle:
            self.repeat_capture()
        else:
            self.repeat_capture_job = self.window.after(200, self.wait_to_repeat_capture, handle, deadline)

    def toggle_game_watch(self, *, use_saved_window=False):
        if self.region_watcher is not None:
            self.region_watcher = None
            self.pending_game_frame = None
            if self.ocr_job is not None:
                self.window.after_cancel(self.ocr_job)
                self.ocr_job = None
            self.refresh_overlay_controls()
            self.status.set('Автораспознавание области остановлено.')
            return
        handle = self.capture_window if use_saved_window else foreground_window()
        if not (self.restore_saved_region(handle) or
                (self.capture_window == handle and client_bounds(handle) and self.last_capture_bounds)):
            self.status.set(f'Сначала выдели диалог горячей клавишей из самой игры · {self.shortcut.label}')
            return
        if not self.model_available():
            return
        self.game_mode.set(True)
        self.region_watcher = RegionWatcher()
        self.refresh_overlay_controls()
        self.last_watched_text = ''
        self.status.set('Наблюдаю за игровой областью.' if foreground_window() == self.capture_window
                        else 'Автоперевод готов. Вернись в игру.')
        self.poll_game_region()

    def poll_game_region(self):
        self.ocr_job = None
        watcher = self.region_watcher
        if watcher is None:
            return
        if not (self.ocr_capture_pending or self.capturing or self.settings_window):
            bounds = self.current_capture_bounds()
            if bounds and foreground_window() != self.handle:
                self.ocr_capture_pending = True
                Thread(target=self.read_game_region, args=(watcher, bounds), daemon=True).start()
        self.ocr_job = self.window.after(self.overlay['interval'], self.poll_game_region)

    def read_game_region(self, watcher, bounds):
        try:
            image = ImageGrab.grab(bbox=bounds, all_screens=True)
        except OSError:
            image = None
        self.messages.put(('game-frame', (watcher, bounds, image)))

    def accept_game_frame(self, watcher, bounds, image):
        self.ocr_capture_pending = False
        if (watcher is not self.region_watcher or image is None or self.capturing
                or self.current_capture_bounds() != bounds or (self.busy and self.active_watched_text is None)):
            return
        if not watcher.ready(image, monotonic()):
            return
        if not self.busy:
            self.start_screen_translation(image, bounds, watched=True)
            return
        profile = self.game_profile_options()
        code = profile.get('source_language', self.source_language)
        mode = profile.get('ocr_mode', self.ocr_mode)
        self.ocr_capture_pending = True
        Thread(target=self.read_game_text, args=(watcher, bounds, image, code, mode), daemon=True).start()

    def read_game_text(self, watcher, bounds, image, code, mode):
        try:
            recognized = self.recognize_image(image, code, mode)
        except Exception:
            recognized = None
        self.messages.put(('game-text', (watcher, bounds, image, recognized)))

    def accept_game_text(self, watcher, bounds, image, recognized):
        self.ocr_capture_pending = False
        if (watcher is not self.region_watcher or recognized is None or self.capturing
                or self.current_capture_bounds() != bounds):
            return
        text = ' '.join(recognized[0].split())
        if not text or text in (self.active_watched_text, self.last_watched_text):
            return
        if self.busy and self.active_watched_text is None:
            return
        self.pending_game_frame = (watcher, bounds, image, recognized)
        if self.cancel_event is not None:
            self.cancel_event.set()

    def show_previous_translation(self):
        if self.busy:
            return
        if self.recent_captures:
            latest = self.recent_captures[-1]
            entry = (self.recent_captures[-2] if len(self.recent_captures) > 1 and
                     self.popup is not None and self.popup_text == latest[1] else latest)
            bounds, translation, original = entry[:3]
            self.close_popup()
            self.show_translation_popup(bounds)
            self.popup_text, self.popup_original = translation, original
            self.popup.show(translation, ready=True)
            self.arm_popup_hide()
        elif self.last_completed:
            self.restore_from_tray()
        else:
            self.status.set('Сделай первый перевод, чтобы открыть его здесь.')

    def toggle_popup_interaction(self):
        if not self.game_mode.get():
            return
        self.popup_interactive = not self.popup_interactive
        if self.popup is not None:
            self.popup.set_click_through(not self.popup_interactive)
        if self.save_tool_settings({'popup_click_through': not self.popup_interactive}):
            self.status.set('Оверлей принимает клики.' if self.popup_interactive else 'Клики проходят сквозь оверлей.')
        self.refresh_overlay_controls()

    def copy_popup(self):
        if self.popup_text:
            self.write_clipboard(self.popup_text, 'Перевод скопирован.')

    def copy_popup_original(self):
        if self.popup_original:
            self.write_clipboard(self.popup_original, 'Оригинал скопирован.')

    def edit_popup_original(self):
        if self.popup_original and not self.busy:
            text = self.popup_original
            self.restore_from_tray()
            self.set_source_text(text)
            self.source.focus_set()

    def remember_popup_term(self):
        selected = self.selected_text(self.popup.text) if self.popup is not None else ''
        self.restore_from_tray()
        self.remember_term(initial_translation=selected)

    def bind_clipboard(self, widget, *, allow_paste, popup=False):
        menu = tk.Menu(widget, tearoff=False)
        menu.add_command(label='Копировать', command=lambda: self.copy_selection(widget))
        if allow_paste:
            menu.add_command(label='Вставить', command=lambda: self.paste_selection(widget))
        if popup:
            menu.add_command(label='Копировать оригинал', command=self.copy_popup_original)
            menu.add_command(label='Исправить оригинал', command=self.edit_popup_original)
            if self.game_mode.get() and self.capture_profile:
                menu.add_command(label='Добавить термин в словарь…', command=self.remember_popup_term)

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
            if widget is self.source and not self.busy:
                try:
                    content = ImageGrab.grabclipboard()
                    if isinstance(content, Image.Image):
                        self.begin(image=content)
                        return 'break'
                    if isinstance(content, list):
                        path = next((name for name in content if Path(name).suffix.casefold() in IMAGE_SUFFIXES), None)
                        if path:
                            self.begin(path=path)
                            return 'break'
                except OSError:
                    pass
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
            self.auto_job = self.window.after(self.delay, self.run_auto_translation)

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
            self.status.set('Выдели текст на экране или вставь его в поле оригинала.')

    def begin(self, *, image=None, path=None, text=None, typed=False, watched=False, alternative=False,
              capture_bounds=None, recognized=None, capture_seconds=0):
        if self.busy or self.capturing or not self.model_available():
            return False
        self.cancel_auto_translation()
        if self.popup_hide_job is not None:
            self.window.after_cancel(self.popup_hide_job)
            self.popup_hide_job = None
        self.request_started = monotonic() - capture_seconds
        self.first_render = None
        cancel_event = self.cancel_event = Event()
        self.typed_request = text if typed else None
        self.alternative_request = alternative
        self.copy_this_request = typed or (text is None and capture_bounds is None and not watched)
        self.request_capture_bounds = capture_bounds
        self.active_watched_text = None
        self.set_busy(True)
        if not watched and not alternative:
            self.replace(self.output, '', readonly=True)
            if text is None:
                self.set_source_text('')
        if not watched:
            self.status.set('Распознаю текст…' if text is None else 'Перевожу…')
        profile = self.game_profile_options() if capture_bounds is not None else {}
        Thread(target=self.process, args=(image, path, text, profile.get('source_language', self.source_language),
                                          profile.get('target_language', self.target_language), cancel_event,
                                          monotonic(), watched, alternative, profile, recognized, capture_seconds),
               daemon=True).start()
        return True

    def activate_model(self, key):
        if self.resources_busy() or self.capturing or self.update_download is not None:
            raise ValueError('Дождись завершения текущей задачи.')
        if key not in MODELS or find_model(self.engine_folder, key) is None:
            raise ValueError('Модель не найдена.')
        if self.ocr_mode == 'vision' and not vision_available(self.engine_folder, key == SMALL_MODEL):
            raise ValueError('Для этой модели скачай её модуль изображений или переключись на OCR.')
        save_settings(self.settings_path, {'model_id': key})
        self.model_id = key
        self.needs_model = False
        self.model_button.pack_forget()
        self.release_resources()
        self.status.set(self.engine_state())

    def model_available(self):
        if not self.needs_model:
            return True
        if self.window.state() == 'withdrawn':
            self.restore_from_tray()
        return False

    def start_model_download(self):
        if not self.needs_model:
            return
        if self.model_downloading:
            self.model_cancel.set()
            self.model_button.configure(text='Отменяю…', state='disabled')
            return
        self.model_cancel.clear()
        self.model_downloading = True
        self.model_button.configure(text='Отменить загрузку', state='normal')
        self.status.set(f'Подключаюсь · {MODELS[self.model_id].title}')
        Thread(target=self.install_model, daemon=True).start()

    def install_model(self):
        last_update = 0.0

        def progress(size):
            nonlocal last_update
            now = monotonic()
            if now - last_update >= 0.3 or size == MODELS[self.model_id].size:
                self.messages.put(('model-progress', size))
                last_update = now

        try:
            result = download_model(self.translator.folder, progress, self.model_cancel, model_id=self.model_id)
        except (OSError, RuntimeError, HTTPException, ValueError) as error:
            self.messages.put(('model-error', str(error)))
            return
        if result is None:
            self.messages.put(('model-error', ''))
        elif not self.translator.closed.is_set():
            self.messages.put(('model-ready', None))

    def stop_translation(self):
        self.pending_game_frame = None
        if self.cancel_event is not None:
            self.cancel_event.set()
            self.translate_when_ready = False
            self.cancel_auto_translation()

    @staticmethod
    def timing_label(timing):
        if not timing.get('show'):
            return ''
        items = [f'{timing["total"]:.2f} с всего']
        if timing.get('cached'):
            items.append('кэш')
        elif timing.get('first_token_seconds') is not None:
            items.append(f'первые слова за {timing["first_token_seconds"]:.2f} с')
        if timing.get('tokens_per_second'):
            items.append(f'{timing["tokens_per_second"]:.1f} токенов/с')
        if timing.get('ocr') is not None:
            items.append(f'OCR {timing["ocr"]:.2f} с')
        if timing.get('capture'):
            items.append(f'захват {timing["capture"]:.2f} с')
        if timing.get('backend'):
            backend = timing['backend'].upper()
            if timing.get('gpu_layers'):
                layers = timing['gpu_layers']
                total = timing.get('total_gpu_layers')
                if total and layers < total:
                    backend = f'GPU + CPU · слоёв на GPU: {layers}/{total}'
                else:
                    backend += f' · слоёв на GPU: {layers}'
            items.append(backend)
        if timing.get('missing'):
            items.append('проверь числа и обозначения')
        return ' · ' + ' · '.join(items)

    @staticmethod
    def translation_label(code, target):
        label = TARGET_OPTIONS[target].lower()
        return f' · {TARGET_OPTIONS[code]} → {label}' if code in TARGET_OPTIONS else f' · {label}'

    def recognize_image(self, image, code, mode):
        rgb = image.convert('RGB') if image.mode != 'RGB' else image
        signature = (rgb.size, code, mode, blake2b(rgb.tobytes(), digest_size=16).digest())
        with self.recognition_lock:
            if signature in self.ocr_cache:
                self.ocr_cache.move_to_end(signature)
                text, uncertain = self.ocr_cache[signature]
                return text, uncertain, 0
            started = monotonic()
            if self.recognizer is None:
                self.recognizer = Recognizer(threads=2 if self.profile in ('game', 'eco') else 4)
            result = self.recognizer.recognize_details(rgb, code, mode=mode)
            value = (result.text, result.uncertain, monotonic() - started)
            if len(result.text) <= 12000:
                self.ocr_cache[signature] = value[:2]
                if len(self.ocr_cache) > 16:
                    self.ocr_cache.popitem(last=False)
            return value

    def translate_picture(self, image, code, target, profile, cancel_event, started, timing):
        if not vision_available(self.translator.folder, self.model_id == SMALL_MODEL):
            raise RuntimeError('Модуль изображений не установлен. Выбери обычное распознавание в настройках.')
        target = resolve_target(target, code, '')
        self.messages.put(('status', 'Перевожу изображение напрямую…'))
        style = TRANSLATION_STYLES[profile.get('translation_style', self.translation_style)]
        rgb = image.convert('RGB') if image.mode != 'RGB' else image
        key = ('vision', self.model_id, self.profile, rgb.size, blake2b(rgb.tobytes(), digest_size=16).digest(), code, target, style)
        result = self.memory_cache.get(key)
        if result is None:
            result = self.translator.translate_image(
                rgb, code, target, style=style, cancel_event=cancel_event,
                on_partial=lambda raw: self.queue_partial(cancel_event, raw), on_stats=timing.update)
            if not cancel_event.is_set():
                self.cache_result(key, result)
        else:
            timing['cached'] = True
            self.memory_cache.move_to_end(key)
        if cancel_event.is_set():
            raise TranslationCancelled()
        timing['total'] = monotonic() - started + timing['capture']
        self.messages.put(('translation', (result, code, target, '', timing, image, 'vision')))

    def cache_result(self, key, result):
        if result and len(result) <= 12000 and not result.endswith('\n…'):
            self.memory_cache[key] = result
            self.memory_cache.move_to_end(key)
            if len(self.memory_cache) > 96:
                self.memory_cache.popitem(last=False)

    def process(self, image, path, text, code, target, cancel_event, started, watched, alternative, profile, recognized,
                capture_seconds):
        timing = {'show': self.detailed_timing, 'profile': profile.get('name', ''), 'capture': capture_seconds}
        try:
            if self.translator.closed.is_set():
                return
            if cancel_event.is_set():
                raise TranslationCancelled()
            if text is None:
                mode = profile.get('ocr_mode', self.ocr_mode)
                if path:
                    image = load_image(path)
                if mode == 'vision' and not watched and (target != AUTO or code != AUTO):
                    self.translate_picture(image, code, target, profile, cancel_event, started, timing)
                    return
                if not watched:
                    self.messages.put(('status', 'Распознаю текст…'))
                if mode == 'vision':
                    mode = 'normal'
                    timing['auto_ocr'] = True
                text, uncertain, ocr_seconds = recognized or self.recognize_image(image, code, mode)
                if ocr_seconds:
                    timing['ocr'] = ocr_seconds
                normalized = ' '.join(text.split())
                if watched and (not normalized or normalized == self.last_watched_text):
                    self.messages.put(('skipped-frame', None))
                    return
                if not normalized:
                    self.messages.put(('error', 'Текст не найден. Попробуй выделить другую область.'))
                    return
                if cancel_event.is_set():
                    raise TranslationCancelled()
                if watched:
                    self.messages.put(('watch-started', normalized))
                self.messages.put(('source', text))
                if uncertain:
                    self.messages.put(('ocr-uncertain', uncertain))
            code, target = resolve_direction(code, target, text)
            self.messages.put(('status', f'Перевожу…{self.translation_label(code, target)}'))
            try:
                glossary = {entry.source.casefold(): entry for entry in self.workspace_data.glossary()}
                if profile.get('name'):
                    glossary.update((entry.source.casefold(), entry)
                                    for entry in self.workspace_data.glossary(profile['name']))
            except (OSError, sqlite3.Error):
                glossary = {}
            context = build_prompt_context(text, glossary.values())
            style = TRANSLATION_STYLES[profile.get('translation_style', self.translation_style)]
            if alternative:
                style = ('Дай два коротких варианта перевода выбранной фразы, каждый с новой строки, '
                         'и одним предложением на языке перевода поясни разницу в значении.')
            elif profile.get('keep_lines'):
                style += ' Сохраняй каждый пункт меню или задания отдельной строкой.'
            key = cache_key(text, code, target, model=self.model_id,
                            profile=(self.profile, profile.get('name', '')), context=f'{style}\n{context}')
            result = self.memory_cache.get(key)
            if result is None:
                result = self.translator.translate(
                    text, code, target, context=context, style=style, cancel_event=cancel_event,
                    on_partial=lambda raw: self.queue_partial(cancel_event, raw),
                    on_stats=timing.update,
                )
                if not cancel_event.is_set():
                    self.cache_result(key, result)
            else:
                self.memory_cache.move_to_end(key)
                timing['cached'] = True
            if cancel_event.is_set():
                raise TranslationCancelled()
            timing['watched'] = watched
            if alternative:
                mode = 'alternative'
            else:
                mode = 'normal'
            timing['total'] = monotonic() - started + capture_seconds
            if not alternative:
                timing['missing'] = protected_translation_items(text, result)
            self.messages.put(('translation', (result, code, target, text, timing, image, mode)))
        except TranslationCancelled:
            self.messages.put(('cancelled', None))
        except Exception as error:
            self.messages.put(('error', f'Не получилось перевести. {error}'))

    def set_busy(self, busy):
        if busy and self.language_menu is not None:
            self.language_menu.close()
        self.last_use = monotonic()
        self.busy = busy
        self.update_original_button()
        for widget in (self.capture_button, self.file_button, self.translate_button, self.clear_button):
            widget.configure(state='disabled' if busy else 'normal')
        self.source.configure(state='disabled' if busy and self.typed_request is None else 'normal')
        for picker in (self.language_picker, self.target_picker):
            picker.configure(state='disabled' if busy else 'readonly')
        self.swap_button.configure(state='disabled' if busy else 'normal')
        self.stop_button.configure(state='normal' if busy else 'disabled')

    def update_stream(self, value):
        # Append deltas instead of rebuilding a long document on every token.
        old = self.output.get('1.0', 'end-1c')
        if not value.startswith(old):
            self.replace(self.output, value, readonly=True)
        elif len(value) > len(old):
            self.output.configure(state='normal')
            self.output.insert('end', value[len(old):])
            self.output.configure(state='disabled')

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
        self.model_cancel.set()
        if self.update_download is not None:
            self.update_download[2].set()
        self.stop_translation()
        self.stop_speech()
        self.cancel_auto_translation()
        self.window.after_cancel(self.idle_job)
        self.window.after_cancel(self.poll_job)
        for job in (self.ocr_job, self.repeat_capture_job):
            if job is not None:
                self.window.after_cancel(job)
        self.close_popup()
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
        for identifier in self.registered_overlay_keys:
            USER32.UnregisterHotKey(self.handle, identifier)
        self.tray.remove()
        SHELL32.DragAcceptFiles(self.handle, False)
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
    first_run = not (ROOT / 'settings.json').exists()
    app = ScreenTranslator(window, start_in_tray=start_in_tray)
    from app_update import confirm_startup
    window.after_idle(confirm_startup, ROOT)
    if first_run and not args:
        window.after_idle(app.guide)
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
