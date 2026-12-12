"""Responsive layout and desktop preferences for the translator."""
import ctypes
from time import monotonic
import tkinter as tk
from tkinter import ttk
import winreg


def system_theme(fallback):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize') as key:
            return 'light' if winreg.QueryValueEx(key, 'AppsUseLightTheme')[0] else 'dark'
    except OSError:
        return fallback


def motion_allowed():
    enabled = ctypes.c_int()
    return bool(ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0)
                and enabled.value)


class Desktop:
    def load_desktop(self, settings):
        self.follow_windows = settings.get('follow_windows') is True
        if self.follow_windows:
            self.theme = system_theme(self.theme)
        self.motion = settings.get('animations') is not False
        self.animations = self.motion and motion_allowed()
        self.auto_copy = settings.get('auto_copy') is True
        self.delay = settings.get('delay_ms')
        if type(self.delay) is not int or self.delay not in (300, 500, 1000, 1500, 2000, 3000):
            self.delay = 1000
        self.text_size = settings.get('text_size')
        if type(self.text_size) is not int or self.text_size not in (11, 12, 14, 16, 18, 20):
            self.text_size = 12

    def reveal(self, dialog):
        if not self.animations:
            dialog.attributes('-alpha', 1)
            return
        start = monotonic()

        def step():
            t = min(1, (monotonic() - start) / .16)
            dialog.attributes('-alpha', 1 - .95 * (1 - t)**3)
            if t < 1:
                dialog.fade_job = dialog.after(10, step)
            else:
                dialog.fade_job = None

        def cancel(event):
            if event.widget is dialog and dialog.fade_job:
                dialog.after_cancel(dialog.fade_job)

        dialog.bind('<Destroy>', cancel, add='+')
        step()

    def clear_fields(self):
        if self.busy:
            return
        self.cancel_auto_translation()
        self.set_source_text('')
        self.replace(self.output, '', readonly=True)
        self.last_translation = self.last_completed = self.last_image = self.last_target = None
        self.update_original_button()
        self.detected.configure(text='Язык оригинала')
        self.status.set('Готов к переводу')
        self.source.focus_set()

    def responsive(self, body, title, source_header, target_header, source_actions, result_actions, footer):
        narrow = None
        ratio = .5
        grip = ttk.Label(body, text='⋮', cursor='sb_h_double_arrow', anchor='center')
        grip.grid(row=3, column=1, sticky='ns')

        def size():
            left = max(source_actions.winfo_reqwidth(), source_header.winfo_reqwidth())
            right = max(result_actions.winfo_reqwidth(), target_header.winfo_reqwidth())
            return left, right, body.winfo_width() - self.swap_button.winfo_reqwidth() - 54

        def split():
            left, right, available = size()
            width = max(left, min(available - right, round(available * ratio)))
            body.columnconfigure(0, weight=0, minsize=width, uniform='')
            body.columnconfigure(2, weight=1, minsize=right, uniform='')

        def drag(event):
            nonlocal ratio
            ratio = (event.x_root - body.winfo_rootx() - 22) / max(1, size()[2])
            split()

        def layout(event):
            nonlocal narrow
            left, right, available = size()
            compact = available < 2 * max(left, right) or event.width < 810
            if not compact:
                split()
            if compact == narrow:
                return
            narrow = compact
            title.configure(text='EZ' if compact else 'EZ Capture Translator')
            if compact:
                grip.grid_remove()
                body.columnconfigure(0, weight=1, minsize=0, uniform='')
                body.columnconfigure(2, weight=0, minsize=0, uniform='')
            else:
                grip.grid()
            body.rowconfigure(6, weight=int(compact))
            for widget, row in ((source_header, 2), (self.source.master, 3), (source_actions, 4)):
                widget.grid_configure(row=row, columnspan=3 if compact else 1)
            for widget, row in ((target_header, 5), (self.output.master, 6), (result_actions, 7)):
                widget.grid_configure(row=row if compact else row - 3, column=0 if compact else 2,
                                      columnspan=3 if compact else 1)
            self.swap_button.grid_configure(column=2 if compact else 1, row=5 if compact else 2)
            footer.grid_configure(row=8)

        grip.bind('<B1-Motion>', drag)
        body.bind('<Configure>', layout)

    def guide(self):
        existing = getattr(self, 'guide_window', None)
        if existing is not None and existing.winfo_exists():
            existing.lift()
            return
        dialog = self.guide_window = tk.Toplevel(self.window)
        dialog.transient(self.window)
        dialog.title('Быстрый старт')
        dialog.resizable(False, False)
        panel = ttk.Frame(dialog, padding=20)
        panel.pack(fill='both', expand=True)
        panel.columnconfigure(1, weight=1)
        heading = ('Segoe UI Semibold', 13)
        ttk.Label(panel, text='Как перевести', font=heading).grid(
            row=0, columnspan=2, sticky='w', pady=(0, 10))
        ttk.Label(panel, text='Перевод на').grid(row=1, column=0, sticky='w')
        target = ttk.Combobox(panel, values=self.target_picker['values'], state='readonly', width=32)
        target.current(self.target_picker.current())
        target.grid(row=1, column=1, sticky='ew')

        def select(_event):
            if self.busy:
                target.current(self.target_picker.current())
                return
            self.target_picker.current(target.current())
            self.select_target_language(None)

        target.bind('<<ComboboxSelected>>', select)
        for row, (label, hint) in enumerate((
                ('На экране', f'Нажми {self.shortcut.label} и обведи текст мышью.'),
                ('В другой программе', 'Чтобы перевести выделенный текст, нажми Ctrl+C+C.'),
                ('В переводчике', 'Введи текст и нажми Enter.'),
                ('Картинка', 'Вставь её через Ctrl+V или перетащи в окно.')), 2):
            ttk.Label(panel, text=label, style='Hint.TLabel').grid(
                row=row, column=0, sticky='w', padx=(0, 18), pady=5)
            ttk.Label(panel, text=hint).grid(row=row, column=1, sticky='w')

        def configure_page(index):
            dialog.destroy()
            if index is None:
                self.edit_game_hotkeys(self.window)
            else:
                self.open_settings(page=index)

        ttk.Label(panel, text='Что настроить', font=heading).grid(
            row=6, columnspan=2, sticky='w', pady=(14, 6))
        for row, (label, hint, page) in enumerate((
                ('Клавиши захвата', 'Нажми на поле, зажми Ctrl, Alt или Shift и нажми ещё одну клавишу. Нажми «Сохранить».', 2),
                ('Клавиши для игр', 'Впиши сочетания, например Ctrl+Alt+O. Нажми «Сохранить».', None),
                ('Перевод', 'Автоперевод, копирование и история.', 0),
                ('Внешний вид', 'Тема, размер текста и анимации.', 1),
                ('Инструменты', 'Обновления, распознавание, голос и выбор устройства.', 3)), 7):
            ttk.Button(panel, text=label, width=0, padding=(9, 4),
                       command=lambda i=page: configure_page(i)).grid(
                           row=row, column=0, sticky='ew', pady=3, padx=(0, 14))
            ttk.Label(panel, text=hint, style='Hint.TLabel', wraplength=330).grid(
                row=row, column=1, sticky='w')
        done = ttk.Button(panel, text='Понятно', style='Accent.TButton', command=dialog.destroy)
        done.grid(row=12, columnspan=2, sticky='e', pady=(12, 0))
        dialog.bind('<Escape>', lambda _: dialog.destroy())
        self.remember_dialog_position(dialog, 'guide')
        done.focus_set()

    def style_buttons(self):
        """Share nine-slice button images between windows and both themes."""
        from PIL import Image, ImageDraw, ImageTk
        palette = self.palette
        first = not hasattr(self, 'button_images')
        if first:
            self.button_images = {}
        for accent in (False, True):
            style = 'Accent.TButton' if accent else 'TButton'
            base = '#61e5c1' if accent and self.theme == 'dark' else palette['accent' if accent else 'control']
            hover = '#88efd3' if accent and self.theme == 'dark' else palette['pressed' if accent else 'hover']
            normal = Image.new('RGB', (90, 90), base)
            active = Image.new('RGB', (90, 90), hover)
            frames = []
            for index in range(7):
                fill = Image.blend(normal, active, index / 6).getpixel((0, 0))
                frames.append(fill)
            frames.extend((palette['control'], palette['border']))
            for i, fill in enumerate(frames):
                tile = Image.new('RGB', (90, 90), palette['background'])
                ImageDraw.Draw(tile).rounded_rectangle((0, 0, 89, 89), radius=25, fill=fill)
                tile = tile.resize((30, 30), Image.Resampling.LANCZOS)
                if first:
                    self.button_images[style, i] = ImageTk.PhotoImage(tile, master=self.window)
                else:
                    self.button_images[style, i].paste(tile)
            if first:
                for i in range(7):
                    element = f'EZ{i}.{style}.border'
                    self.style.element_create(element, 'image', self.button_images[style, i],
                                              ('disabled', self.button_images[style, 7]),
                                              ('pressed', self.button_images[style, 8]), border=10, padding=2)
                    layout = [(element, {'sticky': 'nswe', 'children': [
                        ('Button.focus', {'sticky': 'nswe', 'children': [
                            ('Button.padding', {'sticky': 'nswe', 'children': [
                                ('Button.label', {'sticky': 'nswe'})]})]})]})]
                    self.style.layout(f'Step{i}.{style}' if i else style, layout)
        ink = palette['background'] if self.theme == 'dark' else 'white'
        self.style.configure('Accent.TButton', foreground=ink, focuscolor=ink, font=('Segoe UI Semibold', 10))
        self.style.map('Accent.TButton', foreground=[('disabled', palette['muted']), ('pressed', palette['text'])])
        if first:
            # Keep keyboard activation and the native ttk press bindings.
            for event, target in (('<Enter>', 6), ('<Leave>', 0)):
                self.window.bind_class('TButton', event, lambda e, to=target: self.hover(e.widget, to), add='+')

    def hover(self, button, target):
        style = button.cget('style') or 'TButton'
        if style.startswith('Step'):
            style = style.split('.', 1)[1]
        if style not in ('TButton', 'Accent.TButton'):
            return
        if getattr(button, 'hover_job', None):
            button.after_cancel(button.hover_job)
        else:
            if not hasattr(button, 'hover_step'):
                button.hover_step = 0
                def cancel(event):
                    if button.hover_job:
                        button.after_cancel(button.hover_job)
                button.bind('<Destroy>', cancel, add='+')
        start = monotonic()
        initial = button.hover_step
        def step():
            t = min(1, (monotonic() - start) / .12) if self.animations else 1
            index = round(target + (initial - target) * (1 - t)**2)
            button.configure(style=f'Step{index}.{style}' if index else style)
            button.hover_step = index
            button.hover_job = button.after(12, step) if index != target else None
        step()

    def toolbar_icons(self):
        from PIL import Image, ImageDraw, ImageTk
        size = round(17 * self.window.winfo_fpixels('1i') / 96)
        for button in (self.capture_button, self.file_button):
            icon = Image.new('RGBA', (72, 72))
            draw = ImageDraw.Draw(icon)
            if button is self.capture_button:
                ink = self.palette['background'] if self.theme == 'dark' else 'white'
                for x, dx in ((5, 1), (66, -1)):
                    for y, dy in ((5, 1), (66, -1)):
                        draw.line((x + dx*17, y, x, y, x, y + dy*17), fill=ink, width=6)
                draw.line((22, 36, 50, 36), fill=ink, width=5)
                draw.line((36, 22, 36, 50), fill=ink, width=5)
            else:
                ink = self.palette['text']
                draw.rounded_rectangle((3, 8, 68, 63), radius=9, outline=ink, width=5)
                draw.ellipse((41, 18, 52, 29), fill=ink)
                draw.line((6, 51, 24, 33, 39, 48, 48, 39, 65, 56), fill=ink, width=5)
            button.icon = ImageTk.PhotoImage(icon.resize((size, size), Image.Resampling.LANCZOS),
                                              master=self.window)
            button.configure(image=button.icon, compound='left')

class SettingsTabs(ttk.Frame):
    """Fixed-size pages with keyboard navigation and a sliding accent."""
    def __init__(self, parent, app, titles):
        super().__init__(parent)
        self.app = app
        self.current = 0
        self.job = None
        self.buttons = []
        self.toggles = []
        bar = ttk.Frame(self)
        bar.pack(fill='x')
        for index, title in enumerate(titles):
            bar.columnconfigure(index, weight=1)
            button = ttk.Button(bar, text=title, width=0, style='Section.TButton',
                                command=lambda i=index: self.select(i))
            button.grid(row=0, column=index, sticky='ew')
            button.bind('<Left>', lambda _: self.select(self.current - 1))
            button.bind('<Right>', lambda _: self.select(self.current + 1))
            self.buttons.append(button)
        self.track = tk.Canvas(self, height=2, width=1, highlightthickness=0, bd=0)
        self.track.pack(fill='x')
        self.marker = self.track.create_rectangle(0, 0, 0, 2, outline='')
        stack = ttk.Frame(self)
        stack.pack(fill='both', expand=True, pady=(18, 0))
        stack.columnconfigure(0, weight=1)
        self.pages = [ttk.Frame(stack, padding=(6, 0)) for _ in titles]
        for page in self.pages:
            page.grid(row=0, column=0, sticky='nsew')
        for button in self.buttons:
            button.bind('<Configure>', lambda _: self.position(False))
        self.bind('<Map>', lambda _: self.select(self.current))
        self.track.bind('<Configure>', lambda _: self.position(False))
        self.bind('<Destroy>', lambda _: self.cancel())
        self.select(0, focus=False)
        self.refresh()

    def refresh(self):
        palette = self.app.palette
        self.track.configure(background=palette['border'])
        accent = '#61e5c1' if self.app.theme == 'dark' else palette['accent']
        self.track.itemconfigure(self.marker, fill=accent)
        for toggle in self.toggles:
            toggle.redraw(False)

    def select(self, index, focus=True):
        self.current = index % len(self.pages)
        if focus and self.winfo_ismapped():
            stack = self.pages[0].master
            if stack.grid_propagate():
                stack.configure(width=stack.winfo_reqwidth(), height=stack.winfo_reqheight())
                stack.grid_propagate(False)
            for i, page in enumerate(self.pages):
                if i == self.current:
                    page.grid()
                else:
                    page.grid_remove()
        self.pages[self.current].tkraise()
        for i, button in enumerate(self.buttons):
            button.state(['selected' if i == self.current else '!selected'])
            button.configure(takefocus=i == self.current)
        if focus:
            self.buttons[self.current].focus_set()
        self.position(focus and self.app.animations)
        return 'break'

    def cancel(self):
        if self.job is not None:
            self.after_cancel(self.job)
            self.job = None

    def position(self, animate):
        self.cancel()
        button = self.buttons[self.current]
        left = button.winfo_x() + 6
        right = left + button.winfo_width() - 12
        x, _, y, _ = self.track.coords(self.marker)
        start = monotonic()

        def move():
            t = min(1, (monotonic() - start) / .18) if animate else 1
            rest = (1 - t)**3
            self.track.coords(self.marker, left + (x-left)*rest, 0, right + (y-right)*rest, 2)
            self.job = self.after(8, move) if t < 1 else None
        move()

    def switch(self, parent, *, text, variable):
        from PIL import Image, ImageDraw, ImageTk
        button = ttk.Checkbutton(parent, text=text, variable=variable, style='Switch.TCheckbutton',
                                 compound='left', cursor='hand2')
        self.toggles.append(button)
        scale = self.winfo_fpixels('1i') / 96
        size = (round(41 * scale), round(20 * scale))
        button.progress = float(variable.get())
        button.job = None

        def cancel():
            if button.job is not None:
                button.after_cancel(button.job)
                button.job = None

        def redraw(animate=True):
            cancel()
            palette = self.app.palette
            accent = '#61e5c1' if self.app.theme == 'dark' else palette['accent']
            target = float(variable.get())
            initial = button.progress
            start = monotonic()

            def draw():
                t = min(1, (monotonic() - start) / .15) if animate and self.app.animations else 1
                progress = target + (initial - target) * (1 - t)**3
                button.progress = progress
                def mix(a, b):
                    return tuple(round(x + (y-x)*progress) for x, y in zip(
                        bytes.fromhex(a[1:]), bytes.fromhex(b[1:])))
                tile = Image.new('RGB', (164, 80), palette['background'])
                pen = ImageDraw.Draw(tile)
                pen.rounded_rectangle((0, 4, 131, 75), radius=36, fill=mix(palette['muted'], accent))
                x = 10 + round(60 * progress)
                pen.ellipse((x, 14, x+51, 65), fill=mix('#ffffff', palette['background']
                                                        if self.app.theme == 'dark' else '#ffffff'))
                tile = tile.resize(size, Image.Resampling.LANCZOS)
                if hasattr(button, 'thumb'):
                    button.thumb.paste(tile)
                else:
                    button.thumb = ImageTk.PhotoImage(tile, master=button)
                    button.configure(image=button.thumb)
                button.job = button.after(8, draw) if t < 1 else None
            draw()

        button.redraw = redraw
        trace = variable.trace_add('write', lambda *_: redraw())
        def cleanup(_event):
            cancel()
            variable.trace_remove('write', trace)
        button.bind('<Destroy>', cleanup)
        redraw(False)
        return button

def install_focus_cues(window, style):
    """Keep keyboard focus visible, suppress clam's dotted box after pointer input."""
    names = ['TCheckbutton', 'TRadiobutton', 'Switch.TCheckbutton', 'TButton', 'Accent.TButton']
    names += [f'Step{i}.{name}' for name in ('TButton', 'Accent.TButton') for i in range(1, 7)]
    keyboard = {name: style.layout(name) for name in names}

    def pointer_layout(elements):
        result = []
        for element, options in elements:
            attrs = options.copy()
            if 'children' in attrs:
                attrs['children'] = pointer_layout(attrs['children'])
            if element.endswith('.focus'):
                result.extend(attrs.get('children', []))
            else:
                result.append((element, attrs))
        return result

    pointer = {name: pointer_layout(layout) for name, layout in keyboard.items()}
    active = None

    def apply(layouts):
        nonlocal active
        if active is not layouts:
            for name, layout in layouts.items():
                style.layout(name, layout)
            active = layouts

    apply(pointer)
    window.bind_all('<ButtonPress>', lambda _: apply(pointer), add='+')
    # Tk's default Tab binding stops propagation at the "all" bindtag.
    window.bind('<Tab>', lambda _: apply(keyboard), add='+')
    window.bind_class('Toplevel', '<Tab>', lambda _: apply(keyboard), add='+')
