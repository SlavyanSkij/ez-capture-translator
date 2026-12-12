"""Searchable language lists. Selection codes stay independent of display order."""
import tkinter as tk
from tkinter import ttk


def filtered_codes(choices, recent, query):
    needle = query.casefold().strip().replace('ё', 'е')
    matches = [code for code, label in choices.items()
               if needle in label.casefold().replace('ё', 'е') or needle in code.casefold()]
    if needle:
        return sorted(matches, key=lambda code: (code.casefold() != needle,
                      not choices[code].casefold().startswith(needle), choices[code]))
    return sorted(matches, key=lambda code: (code != 'auto', code not in recent,
                  recent.index(code) if code in recent else 0, choices[code]))


class LanguageMenu(tk.Frame):
    def __init__(self, app, picker, choices):
        palette = app.palette
        super().__init__(app.window, background=palette['border'], padx=1, pady=1)
        self.app, self.picker, self.choices = app, picker, choices
        body = ttk.Frame(self, padding=8)
        body.pack(fill='both', expand=True)
        self.query = tk.StringVar(self)
        self.search = ttk.Entry(body, textvariable=self.query)
        self.search.pack(fill='x')
        self.hint = ttk.Label(body, style='Hint.TLabel')
        self.hint.pack(anchor='w', pady=4)
        self.rows = tk.Listbox(body, height=9, width=32, exportselection=False,
                               font=('Segoe UI', 10), relief='flat', highlightthickness=0,
                               activestyle='none', background=palette['surface'], foreground=palette['text'],
                               selectbackground=palette['accent'], selectforeground='white')
        scroll = ttk.Scrollbar(body, command=self.rows.yview)
        scroll.pack(side='right', fill='y')
        self.rows.configure(yscrollcommand=scroll.set)
        self.rows.pack(fill='both', expand=True)
        self.rows.bind('<ButtonRelease-1>', self.choose)
        for field in (self.rows, self.search):
            field.bind('<Return>', self.choose)
            field.bind('<Escape>', lambda _: self.close())
        self.search.bind('<Down>', lambda _: self.move(1))
        self.search.bind('<Up>', lambda _: self.move(-1))
        self.query.trace_add('write', self.refresh)
        self.refresh()
        self.update_idletasks()
        x = picker.winfo_rootx() - app.window.winfo_rootx()
        y = picker.winfo_rooty() - app.window.winfo_rooty() + picker.winfo_height() + 4
        width = min(self.winfo_reqwidth(), app.window.winfo_width()-16)
        height = min(self.winfo_reqheight(), app.window.winfo_height()-16)
        self.place(x=max(8, min(x, app.window.winfo_width()-width-8)),
                   y=min(y, app.window.winfo_height()-height-8), width=width, height=height)
        self.lift()
        self.search.focus_set()

    def refresh(self, *_):
        recent = self.app.recent_languages
        self.codes = filtered_codes(self.choices, recent, self.query.get())
        self.rows.delete(0, 'end')
        for code in self.codes:
            self.rows.insert('end', ('★ ' if code in recent else '') + self.choices[code])
        self.hint.configure(text=('Поиск по названию или коду' + ('  ·  ★ Недавние' if recent else ''))
                            if self.codes else 'Нет совпадений')
        if self.codes:
            self.rows.selection_set(0)
            self.rows.activate(0)
            self.rows.yview_moveto(0)

    def move(self, offset):
        selected = self.rows.curselection()
        if selected:
            row = max(0, min(len(self.codes)-1, selected[0]+offset))
            self.rows.selection_clear(0, 'end')
            self.rows.selection_set(row)
            self.rows.activate(row)
            self.rows.see(row)
        return 'break'

    def choose(self, event=None):
        selection = self.rows.curselection()
        if selection and not self.app.busy:
            code = self.codes[selection[0]]
            picker = self.picker
            self.close()
            picker.current(tuple(self.choices).index(code))
            picker.event_generate('<<ComboboxSelected>>')
        return 'break'

    def close(self):
        if self.app.language_menu is self:
            self.app.language_menu = None
            if str(self.focus_get()).startswith(f'{self}.'):
                self.picker.focus_set()
            self.destroy()
        return 'break'


def attach_picker(app, picker, choices):
    def show(_event):
        old = app.language_menu
        if old is not None:
            old.close()
        if not app.busy and (old is None or old.picker is not picker):
            app.close_tools()
            app.close_release_notes()
            app.language_menu = LanguageMenu(app, picker, choices)
        return 'break'
    for event in ('<ButtonPress-1>', '<Down>', '<space>', '<F4>'):
        picker.bind(event, show)
    picker.bind('<MouseWheel>', lambda _: 'break')
