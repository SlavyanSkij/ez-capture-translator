"""Dialogs for the local translation history and profile glossaries."""

from datetime import datetime
import sqlite3
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from workspace_data import GlossaryEntry, read_glossary, write_glossary


_DATA_ERRORS = (OSError, sqlite3.Error, ValueError, OverflowError)
_GLOSSARY_TYPES = [('CSV', '*.csv'), ('JSON', '*.json')]


def _dialog(parent, name, title, size, palette):
    existing = parent.children.get(name)
    if existing is not None and existing.winfo_exists():
        existing.deiconify()
        existing.lift()
        existing.focus_set()
        return existing, None
    dialog = tk.Toplevel(parent, name=name, background=palette['background'])
    dialog.title(title)
    dialog.transient(parent)
    dialog.minsize(*size)
    dialog.bind('<Escape>', lambda _: dialog.destroy())
    frame = ttk.Frame(dialog, padding=14)
    frame.pack(fill='both', expand=True)
    return dialog, frame


def _table(frame, palette, columns, height):
    style = ttk.Style(frame)
    style.configure('Workspace.Treeview', background=palette['surface'], foreground=palette['text'],
                    fieldbackground=palette['surface'], bordercolor=palette['border'], rowheight=27)
    style.map('Workspace.Treeview', background=[('selected', palette['accent'])],
              foreground=[('selected', 'white')])
    style.configure('Workspace.Treeview.Heading', background=palette['control'], foreground=palette['text'],
                    bordercolor=palette['border'], lightcolor=palette['control'], darkcolor=palette['control'])
    style.map('Workspace.Treeview.Heading', background=[('active', palette['hover'])])
    wrapper = ttk.Frame(frame)
    wrapper.pack(fill='both', expand=True, pady=(8, 0))
    tree = ttk.Treeview(wrapper, columns=tuple(column[0] for column in columns), show='headings',
                        selectmode='browse', height=height, style='Workspace.Treeview')
    scrollbar = ttk.Scrollbar(wrapper, orient='vertical', command=tree.yview)
    tree.configure(yscrollcommand=scrollbar.set)
    tree.pack(side='left', fill='both', expand=True)
    scrollbar.pack(side='right', fill='y')
    for key, title, width, stretch in columns:
        tree.heading(key, text=title)
        tree.column(key, width=width, minwidth=32, stretch=stretch)
    return tree


def _button(parent, title, command, *, side='left'):
    button = ttk.Button(parent, text=title, command=command)
    button.pack(side=side, padx=(0, 6) if side == 'left' else (6, 0))
    return button


def _snippet(text):
    text = ' '.join(text.split())
    return text if len(text) <= 140 else f'{text[:139]}…'


def open_history(parent, workspace, *, palette, on_open, on_copy):
    dialog, frame = _dialog(parent, 'translation_history', 'История переводов', (800, 460), palette)
    if frame is None:
        dialog.refresh_history()
        return dialog

    controls = ttk.Frame(frame)
    controls.pack(fill='x')
    query = tk.StringVar(dialog)
    ttk.Label(controls, text='Поиск').pack(side='left', padx=(0, 8))
    search = ttk.Entry(controls, textvariable=query)
    search.pack(side='left', fill='x', expand=True)
    _button(controls, 'Сбросить поиск', lambda: query.set(''))
    profile_controls = ttk.Frame(frame)
    profile_controls.pack(fill='x', pady=(8, 0))
    ttk.Label(profile_controls, text='Игра / профиль').pack(side='left', padx=(0, 8))
    profile_filter = ttk.Combobox(profile_controls, width=35, state='readonly')
    profile_filter.pack(side='left')
    popdown = dialog.tk.call('ttk::combobox::PopdownWindow', str(profile_filter))
    dialog.tk.call(f'{popdown}.f.l', 'configure', '-background', palette['surface'],
                   '-foreground', palette['text'], '-selectbackground', palette['accent'],
                   '-selectforeground', 'white')
    tree = _table(frame, palette, (
        ('timestamp', 'Время', 125, False),
        ('profile', 'Игра / профиль', 130, True),
        ('source', 'Оригинал', 235, True), ('translation', 'Перевод', 235, True),
    ), 8)
    preview = tk.Text(frame, height=5, width=1, wrap='word', state='disabled',
                      background=palette['surface'], foreground=palette['text'],
                      selectbackground=palette['accent'], selectforeground='white',
                      highlightthickness=1, highlightbackground=palette['border'],
                      highlightcolor=palette['accent'], borderwidth=0, padx=8, pady=6,
                      font=('Segoe UI', 10))
    preview.pack(fill='x', pady=(8, 0))
    actions = ttk.Frame(frame)
    actions.pack(fill='x', pady=(8, 0))
    feedback = tk.StringVar(dialog)
    ttk.Label(frame, textvariable=feedback, wraplength=630).pack(anchor='w', pady=(6, 0))
    entries = {}
    profiles = [None]
    pending = None
    limit = 100

    def selected():
        selection = tree.selection()
        return entries.get(selection[0]) if selection else None

    def update_selection(_event=None):
        entry = selected()
        for button in (open_button, copy_button, source_button):
            button.configure(state='normal' if entry else 'disabled')
        preview.configure(state='normal')
        preview.delete('1.0', 'end')
        if entry:
            preview.insert('1.0', f'{entry.source_language.upper()}  →  {entry.target_language.upper()}\n'
                                  f'{entry.source}\n\n{entry.translation}')
        preview.configure(state='disabled')

    def refresh():
        nonlocal entries, pending, profiles
        if pending is not None:
            dialog.after_cancel(pending)
            pending = None
        previous = tree.selection()
        filter_index = profile_filter.current()
        selected_profile = profiles[filter_index] if filter_index >= 0 else None
        try:
            available_profiles = [None, *workspace.history_profiles()]
            if selected_profile not in available_profiles:
                selected_profile = None
            rows = workspace.history(query.get(), limit=limit + 1, profile=selected_profile)
        except _DATA_ERRORS as error:
            feedback.set(f'Не удалось прочитать историю. {error}')
            return
        if profiles != available_profiles or filter_index < 0:
            profiles = available_profiles
            profile_filter.configure(values=['Все записи', *(profile or 'Без профиля' for profile in profiles[1:])])
            profile_filter.current(profiles.index(selected_profile))
        if len(rows) > limit:
            more_button.pack(side='left', padx=4)
        else:
            more_button.pack_forget()
        entries = {str(entry.id): entry for entry in rows[:limit]}
        tree.delete(*tree.get_children())
        for item, entry in entries.items():
            timestamp = datetime.fromtimestamp(entry.timestamp).strftime('%d.%m.%Y %H:%M')
            tree.insert('', 'end', iid=item, values=(
                timestamp, entry.profile or '—',
                _snippet(entry.source), _snippet(entry.translation),
            ))
        if previous and previous[0] in entries:
            tree.selection_set(previous[0])
            tree.see(previous[0])
        elif entries:
            tree.selection_set(next(iter(entries)))
        feedback.set(f'Показано записей: {len(entries)}' if entries else
                     'Ничего не найдено.' if query.get() else
                     'История пуста. Сохранение переводов можно включить в настройках.')
        update_selection()

    def show_more():
        nonlocal limit
        limit += 100
        refresh()

    def schedule_refresh(*_args):
        nonlocal pending, limit
        limit = 100
        if pending is not None:
            dialog.after_cancel(pending)
        pending = dialog.after(180, refresh)

    def reopen(_event=None):
        entry = selected()
        if entry:
            dialog.destroy()
            on_open(entry)

    def copy(original=False):
        entry = selected()
        if entry:
            on_copy(entry.source if original else entry.translation)
            feedback.set('Оригинал скопирован.' if original else 'Перевод скопирован.')

    def clear_history():
        if not messagebox.askyesno('Очистить историю',
                                   'Удалить все сохранённые переводы?', parent=dialog):
            return
        try:
            workspace.clear_history()
        except _DATA_ERRORS as error:
            feedback.set(f'Не удалось очистить историю. {error}')
            return
        refresh()

    def dispose(event):
        if event.widget is dialog and pending is not None:
            dialog.after_cancel(pending)

    open_button = _button(actions, 'Открыть', reopen)
    copy_button = _button(actions, 'Копировать перевод', copy)
    source_button = _button(actions, 'Копировать оригинал', lambda: copy(True))
    more_button = _button(profile_controls, 'Ещё 100', show_more)
    _button(actions, 'Очистить историю', clear_history, side='right')
    tree.bind('<<TreeviewSelect>>', update_selection)
    tree.bind('<Double-1>', lambda event: reopen() if tree.identify_row(event.y) else None)
    tree.bind('<Return>', reopen)
    tree.bind('<Control-c>', lambda _event: copy())
    dialog.bind('<Control-f>', lambda _event: search.focus_set())
    profile_filter.bind('<<ComboboxSelected>>', lambda _event: refresh())
    dialog.bind('<Destroy>', dispose)
    query.trace_add('write', schedule_refresh)
    dialog.refresh_history = refresh
    update_selection()
    refresh()
    search.focus_set()
    return dialog


def open_glossary(parent, workspace, *, palette, profile='', on_change=None):
    existing = parent.children.get('translation_glossary')
    if existing is not None and existing.profile != profile:
        existing.destroy()
    dialog, frame = _dialog(parent, 'translation_glossary', 'Глоссарий', (600, 400), palette)
    if frame is None:
        return dialog
    dialog.profile = profile
    ttk.Label(frame, text=f'Профиль: {profile}' if profile else 'Глоссарий по умолчанию',
              wraplength=570).pack(anchor='w')
    tree = _table(frame, palette, (
        ('source', 'Исходный термин', 270, True), ('translation', 'Перевод', 270, True),
    ), 8)
    form = ttk.Frame(frame)
    form.pack(fill='x', pady=(8, 0))
    form.columnconfigure((0, 1), weight=1)
    source, translation = tk.StringVar(dialog), tk.StringVar(dialog)
    ttk.Label(form, text='Исходный термин').grid(row=0, column=0, sticky='w', padx=(0, 6))
    ttk.Label(form, text='Перевод').grid(row=0, column=1, sticky='w')
    source_field = ttk.Entry(form, textvariable=source)
    source_field.grid(row=1, column=0, sticky='ew', padx=(0, 6), pady=(3, 0))
    target_field = ttk.Entry(form, textvariable=translation)
    target_field.grid(row=1, column=1, sticky='ew', pady=(3, 0))
    actions = ttk.Frame(frame)
    actions.pack(fill='x', pady=(8, 0))
    file_actions = ttk.Frame(frame)
    file_actions.pack(fill='x', pady=(6, 0))
    feedback = tk.StringVar(dialog)
    ttk.Label(frame, textvariable=feedback, wraplength=550).pack(anchor='w', pady=(6, 0))
    entries = []

    def selected():
        selection = tree.selection()
        return int(selection[0]) if selection else None

    def show_selection(_event=None):
        index = selected()
        remove_button.configure(state='normal' if index is not None else 'disabled')
        if index is not None:
            source.set(entries[index].source)
            translation.set(entries[index].translation)

    def render():
        tree.delete(*tree.get_children())
        for index, entry in enumerate(entries):
            tree.insert('', 'end', iid=str(index), values=(_snippet(entry.source), _snippet(entry.translation)))
        remove_button.configure(state='disabled')

    def new_term():
        if tree.selection():
            tree.selection_remove(*tree.selection())
        source.set('')
        translation.set('')
        source_field.focus_set()

    def persist(updated, message):
        nonlocal entries
        try:
            workspace.set_glossary(profile, updated)
        except _DATA_ERRORS as error:
            feedback.set(f'Не удалось сохранить глоссарий. {error}')
            return
        entries = updated
        new_term()
        render()
        feedback.set(message)
        if on_change is not None:
            on_change()

    def add_or_update(_event=None):
        term, value = source.get().strip(), translation.get().strip()
        if not term or not value:
            feedback.set('Введи термин и перевод.')
            return
        updated = entries.copy()
        index = selected()
        key = term.casefold()
        if any(position != index and entry.source.casefold() == key for position, entry in enumerate(entries)):
            feedback.set('Этот термин уже есть. Выбери его в списке, чтобы изменить перевод.')
            return
        if index is None:
            updated.append(GlossaryEntry(term, value))
        else:
            updated[index] = GlossaryEntry(term, value)
        persist(updated, 'Термин сохранён.')

    def remove():
        index = selected()
        if index is not None:
            persist(entries[:index] + entries[index + 1:], 'Термин удалён.')

    def import_terms():
        filename = filedialog.askopenfilename(parent=dialog, title='Импорт глоссария', filetypes=_GLOSSARY_TYPES)
        if not filename:
            return
        try:
            incoming = read_glossary(filename)
        except _DATA_ERRORS as error:
            feedback.set(f'Не удалось импортировать глоссарий. {error}')
            return
        if not incoming:
            feedback.set('В файле нет терминов.')
            return
        merged = {entry.source.casefold(): entry for entry in entries}
        merged.update((entry.source.casefold(), entry) for entry in incoming)
        persist(list(merged.values()), f'Терминов в файле: {len(incoming)}. Совпадающие термины обновлены.')

    def export_terms():
        filename = filedialog.asksaveasfilename(
            parent=dialog, title='Экспорт глоссария', filetypes=_GLOSSARY_TYPES,
        )
        if not filename:
            return
        try:
            write_glossary(filename, entries)
        except _DATA_ERRORS as error:
            feedback.set(f'Не удалось экспортировать глоссарий. {error}')
        else:
            feedback.set('Глоссарий сохранён.')

    _button(actions, 'Сохранить термин', add_or_update)
    _button(actions, 'Новый термин', new_term)
    remove_button = _button(actions, 'Удалить термин', remove)
    _button(file_actions, 'Импорт CSV / JSON', import_terms)
    _button(file_actions, 'Экспорт CSV / JSON', export_terms)
    tree.bind('<<TreeviewSelect>>', show_selection)
    source_field.bind('<Return>', add_or_update)
    target_field.bind('<Return>', add_or_update)
    render()
    try:
        entries = workspace.glossary(profile)
    except _DATA_ERRORS as error:
        feedback.set(f'Не удалось прочитать глоссарий. {error}')
        for row in (actions, file_actions):
            for button in row.winfo_children():
                button.configure(state='disabled')
        source_field.configure(state='disabled')
        target_field.configure(state='disabled')
    else:
        render()
        source_field.focus_set()
    return dialog
