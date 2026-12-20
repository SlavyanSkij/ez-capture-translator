"""Resource lifecycle. Decisions run on Tk's thread, inference runs on workers."""
import ctypes
import os
from threading import Thread
from time import monotonic
import tkinter as tk
from tkinter import messagebox, ttk

from engine import Translator
from model_download import MODELS, DEFAULT_MODEL

IDLE = {**{f'{n} мин': n for n in (1, 3, 5, 10, 15)}, 'Никогда': 0}


PROFILES = {
    'Экономичный': 'eco', 'Сбалансированный': 'balanced',
    'Максимальная производительность': 'max', 'Игровой': 'game', 'Пользовательский': 'custom',
}
DEVICES = {'Авто': 'auto', 'Видеокарта': 'gpu', 'Процессор': 'cpu'}
HINTS = {
    'eco': 'Только CPU, два потока. Освобождает видеокарту, перевод медленнее.',
    'balanced': 'Авто, до четырёх потоков. Подходит для повседневной работы.',
    'max': 'Авто, до восьми потоков. Выше нагрузка, особенно при переводе на CPU.',
    'game': 'Два потока, низкий приоритет. При 6 ГиБ свободной VRAM или меньше выбирается CPU, если доступен замер. Жёсткого лимита нет.',
    'custom': 'Пустое поле оставляет выбор движку. Слои GPU влияют на расход видеопамяти.',
}


def server_memory(process):
    # The process handle is owned by Popen. Only query while the panel is visible.
    counters = (ctypes.c_size_t * 12)()
    handle = ctypes.c_void_p(int(process._handle))
    if ctypes.windll.psapi.GetProcessMemoryInfo(handle, counters, ctypes.sizeof(counters)):
        return f'{counters[2] // 1048576} МиБ RAM'
    return ''


class Performance:
    def init_resources(self, folder, settings):
        self.engine_folder = folder
        key = settings.get('model_id')
        self.model_id = key if isinstance(key, str) and key in MODELS else DEFAULT_MODEL
        self.profile = settings.get('performance_profile')
        if self.profile not in PROFILES.values():
            custom = self.backend_mode != 'auto' or self.gpu_layers or self.cpu_threads
            self.profile = 'custom' if custom else 'balanced'
        minutes = settings.get('idle_minutes')
        self.idle_minutes = minutes if type(minutes) is int and minutes in IDLE.values() else 5
        self.preload = settings.get('preload_model') is True
        self.unload_tray = settings.get('unload_tray') is True
        self.release_pending = self.warming = False
        self.last_use = monotonic()
        self.translator = self.new_engine()

    def new_engine(self):
        if self.profile == 'custom':
            return Translator(self.engine_folder, backend=self.backend_mode, gpu_layers=self.gpu_layers,
                              cpu_threads=self.cpu_threads, model_id=self.model_id)
        limit = {'balanced': 4, 'game': 2, 'eco': 2, 'max': 8}[self.profile]
        return Translator(self.engine_folder, backend='cpu' if self.profile == 'eco' else 'auto',
                          cpu_threads=min(os.cpu_count() or 1, limit), gaming=self.profile == 'game',
                          model_id=self.model_id)

    def engine_state(self):
        engine = self.translator
        process = getattr(engine, 'process', None)
        if self.warming:
            state = 'прогрев…'
        elif process is None or process.poll() is not None:
            state = 'выгружена'
        elif engine.backend:
            state = engine.backend.upper()
            if engine.gpu_layers:
                state += f' · {engine.gpu_layers} слоёв'
        else:
            state = 'загрузка…'
        return MODELS[self.model_id].title + ' · ' + state

    def warm_engine(self):
        if self.busy or self.warming or self.needs_model or self.model_downloading:
            return
        engine = self.translator
        start = engine.start_vision if self.ocr_mode == 'vision' else engine.start
        self.warming = True
        self.release_pending = False

        def warm():
            try:
                start()
                error = ''
            except Exception as exc:
                error = str(exc)
            self.messages.put(('warmed', error))

        Thread(target=warm, daemon=True).start()

    def resources_busy(self):
        return self.busy or self.warming or self.ocr_capture_pending or self.model_downloading

    def release_resources(self):
        if self.resources_busy():
            self.release_pending = True
            return
        self.release_pending = False
        self.translator.close()
        self.translator = self.new_engine()
        self.recognizer = None
        self.clear_caches()

    def clear_caches(self):
        if not self.resources_busy():
            self.memory_cache.clear()
            self.ocr_cache.clear()

    def check_idle(self):
        elapsed = monotonic() - self.last_use
        if self.release_pending or (self.idle_minutes and elapsed >= self.idle_minutes * 60
                                    and (self.recognizer or getattr(self.translator, 'process', None))):
            if not self.resources_busy():
                self.release_resources()
        self.idle_job = self.window.after(3000, self.check_idle)

    def open_performance(self, parent):
        dialog = self.tool_window('Производительность', None, 'performance', parent=parent)
        frame = ttk.Frame(dialog, padding=16)
        frame.pack(fill='both', expand=True)
        profile = ttk.Combobox(frame, values=tuple(PROFILES), state='readonly', width=42)
        profile.current(list(PROFILES.values()).index(self.profile))
        profile.pack(fill='x')
        hint = ttk.Label(frame, wraplength=410)
        hint.pack(anchor='w', pady=6)
        fields = ttk.Frame(frame)
        fields.pack(fill='x', pady=(0, 10))
        device = ttk.Combobox(fields, values=tuple(DEVICES), state='readonly', width=15)
        device.current(list(DEVICES.values()).index(self.backend_mode))
        threads, layers = ttk.Entry(fields, width=12), ttk.Entry(fields, width=12)
        for i, (name, widget) in enumerate((('Устройство', device), ('Потоки CPU', threads), ('Слои GPU', layers))):
            ttk.Label(fields, text=name).grid(row=0, column=i, sticky='w')
            widget.grid(row=1, column=i, padx=(0, 8))
        threads.insert(0, self.cpu_threads or '')
        layers.insert(0, self.gpu_layers or '')

        def select(event=None):
            code = PROFILES[profile.get()]
            hint.configure(text=HINTS[code])
            for widget in (threads, layers, device):
                active = 'readonly' if widget == device else 'normal'
                widget.configure(state=active if code == 'custom' else 'disabled')
        profile.bind('<<ComboboxSelected>>', select)
        select()
        state = ttk.Label(frame)
        state.pack(anchor='w', pady=(0, 8))
        actions = ttk.Frame(frame)
        actions.pack(fill='x')
        warm = ttk.Button(actions, text='Прогреть', command=self.warm_engine)
        warm.pack(side='left')
        release = ttk.Button(actions, text='Выгрузить модель и OCR', command=self.release_resources)
        release.pack(side='left', padx=6)

        clear = ttk.Button(actions, text='Очистить кэш', command=self.clear_caches)
        clear.pack(side='left')

        def refresh():
            clear.configure(state='disabled' if self.resources_busy() or not (self.ocr_cache or self.memory_cache) else 'normal')
            process = getattr(self.translator, 'process', None)
            usage = server_memory(process) if process and process.poll() is None else ''
            state.configure(text=self.engine_state() + (' · ' + usage if usage else ''), wraplength=410)
            release.configure(state='disabled' if self.resources_busy() else 'normal')
            warm.configure(state='disabled' if self.resources_busy() or self.needs_model else 'normal')
            state.after(500, refresh)
        refresh()
        ttk.Label(frame, text='Выгружать после простоя').pack(anchor='w', pady=(12, 4))
        idle = ttk.Combobox(frame, values=tuple(IDLE), state='readonly')
        idle.current(list(IDLE.values()).index(self.idle_minutes))
        idle.pack(fill='x')
        preload = tk.BooleanVar(value=self.preload)
        tray = tk.BooleanVar(value=self.unload_tray)
        ttk.Checkbutton(frame, text='Прогревать модель при запуске', variable=preload).pack(anchor='w', pady=5)
        ttk.Checkbutton(frame, text='Выгружать при закрытии в трей', variable=tray).pack(anchor='w')
        ttk.Label(frame, text='Активный перевод завершится до выгрузки.\nПри следующем запросе модель загрузится сама.').pack(anchor='w', pady=10)

        def save():
            minutes = IDLE[idle.get()]
            if self.resources_busy():
                messagebox.showinfo('Производительность', 'Дождись завершения работы движка.', parent=dialog)
                return
            mode = PROFILES[profile.get()]
            values = {}
            if mode == 'custom':
                values['backend_mode'] = DEVICES[device.get()]
                for key, widget, limit in [('cpu_threads', threads, 128), ('gpu_layers', layers, 99)]:
                    value = widget.get().strip()
                    if value and (not value.isdecimal() or len(value) > 3 or not 1 <= int(value) <= limit):
                        messagebox.showwarning('Производительность', f'Укажи число от 1 до {limit} или оставь поле пустым.', parent=dialog)
                        widget.focus_set()
                        return
                    values[key] = int(value) if value else None
            if self.save_tool_settings(dict(idle_minutes=minutes, preload_model=preload.get(),
                                            unload_tray=tray.get(), performance_profile=mode, **values)):
                if mode != self.profile or any(getattr(self, k) != v for k, v in values.items()):
                    self.profile = mode
                    for k, v in values.items():
                        setattr(self, k, v)
                    self.release_resources()
                self.idle_minutes, self.preload, self.unload_tray = minutes, preload.get(), tray.get()
                dialog.destroy()
        ttk.Button(frame, text='Сохранить', style='Accent.TButton', command=save).pack(anchor='e')
        self.finish_option_window(dialog, 'performance')
