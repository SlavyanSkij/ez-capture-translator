import tkinter as tk
from tkinter import ttk


COLORS = {'Белый': '#f6f9ff', 'Мятный': '#72f3ce', 'Золотой': '#ffe496'}
INTERVALS = {'Быстро · 300 мс': 300, 'Обычно · 550 мс': 550, 'Экономно · 1 с': 1000}
OPACITY = {'Сплошной': 100, 'Полупрозрачный': 65, 'Лёгкий': 35, 'Без фона': 0}


def parse_overlay(value):
    data = value if isinstance(value, dict) else {}
    result = {}
    for key, choices, default in [('color', COLORS, '#f6f9ff'), ('interval', INTERVALS, 550),
                                  ('background', OPACITY, 65), ('size', None, 16)]:
        item = data.get(key)
        valid = item in choices.values() if choices else type(item) is int and 9 <= item <= 32
        result[key] = item if type(item) is type(default) and valid else default
    return result


def subtitles(canvas, text, size, color, width, max_height):
    canvas.delete('all')
    options = dict(text=text, font=('Segoe UI Semibold', size), width=max(1, width - 24),
                   anchor='n', justify='center')
    for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
        canvas.create_text(width // 2 + dx, 9 + dy, fill='#08111a', **options)
    item = canvas.create_text(width // 2, 9, fill=color, **options)
    height = min(max_height, canvas.bbox(item)[3] + 10)
    canvas.configure(height=height)
    return height


class ToolsPanel(tk.Frame):
    def __init__(self, app):
        super().__init__(app.window, background=app.palette['border'], padx=1, pady=1)
        self.app = app
        panel = ttk.Frame(self, name='content', padding=16)
        panel.pack(fill='both', expand=True)
        self.mode = ttk.Checkbutton(panel, text='Показывать перевод поверх игры', variable=app.game_mode,
                        command=app.save_game_mode)
        self.mode.pack(anchor='w')
        self.clicks = tk.BooleanVar(self)
        self.through = ttk.Checkbutton(panel, text='Клики проходят в игру', variable=self.clicks,
                                       command=app.toggle_popup_interaction)
        self.through.pack(anchor='w', pady=(8, 0))
        ttk.Button(panel, text='Горячие клавиши…', command=self.edit_keys).pack(
            anchor='w', pady=(10, 0))
        self.refresh_game()

    def edit_keys(self):
        self.app.close_tools()
        self.app.edit_game_hotkeys(self.app.window)

    def align(self, _event=None):
        button = self.app.game_button
        x = button.winfo_rootx() - self.app.window.winfo_rootx() + button.winfo_width()
        y = button.winfo_rooty() - self.app.window.winfo_rooty() + button.winfo_height()
        self.place(x=max(self.winfo_reqwidth()+8, x), y=y+6, anchor='ne')
        self.lift()

    def refresh_game(self):
        self.clicks.set(not self.app.popup_interactive)
        self.through.state(['!disabled'] if self.app.game_mode.get() else ['disabled'])
