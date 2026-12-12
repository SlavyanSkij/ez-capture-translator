from pathlib import Path
from tempfile import TemporaryDirectory
import tkinter as tk
from tkinter import ttk
import unittest

from workspace_data import GlossaryEntry, WorkspaceData
from workspace_dialogs import open_glossary, open_history


_PALETTE = dict(background='#161e29', text='#e6edf7', surface='#202b3a', border='#43536b',
                control='#29374a', hover='#3a4b63', accent='#2468c9')


def descendants(window, kind):
    for child in window.winfo_children():
        if isinstance(child, kind):
            yield child
        yield from descendants(child, kind)


def button(window, title):
    return next(widget for widget in descendants(window, ttk.Button) if widget.cget('text') == title)


class WorkspaceDialogsTest(unittest.TestCase):
    def setUp(self):
        try:
            root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f'Tk недоступен: {error}')
        self.addCleanup(root.destroy)
        root.withdraw()
        self.root = root
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.workspace = WorkspaceData(Path(folder.name) / 'workspace.db')

    def test_history_can_reopen_and_copy_a_previously_favorited_translation(self):
        other = self.workspace.record('Open', 'Открыть', 'en', 'ru', timestamp=1)
        favorite = self.workspace.record('Close', 'Закрыть', 'en', 'ru', favorite=True, timestamp=2)
        opened, copied = [], []
        dialog = open_history(self.root, self.workspace, palette=_PALETTE,
                              on_open=opened.append, on_copy=copied.append)
        tree = next(descendants(dialog, ttk.Treeview))
        self.assertEqual(tree.get_children(), (str(favorite), str(other)))
        self.assertNotIn('favorite', tree['columns'])
        tree.selection_set(str(favorite))
        self.root.update()
        button(dialog, 'Копировать перевод').invoke()
        button(dialog, 'Открыть').invoke()
        self.assertEqual(copied, ['Закрыть'])
        self.assertEqual([entry.id for entry in opened], [favorite])

    def test_glossary_add_and_remove_are_persisted_in_current_profile(self):
        dialog = open_glossary(self.root, self.workspace, palette=_PALETTE, profile='game')
        source, translation = list(descendants(dialog, ttk.Entry))
        source.insert(0, 'Save')
        translation.insert(0, 'Сохранить')
        button(dialog, 'Сохранить термин').invoke()
        self.assertEqual(self.workspace.glossary('game'), [GlossaryEntry('Save', 'Сохранить')])
        self.assertEqual(self.workspace.glossary(), [])
        tree = next(descendants(dialog, ttk.Treeview))
        tree.selection_set(tree.get_children()[0])
        self.root.update()
        button(dialog, 'Удалить термин').invoke()
        self.assertEqual(self.workspace.glossary('game'), [])

    def test_reopening_history_refreshes_existing_window(self):
        def show_history():
            return open_history(self.root, self.workspace, palette=_PALETTE,
                                on_open=lambda entry: None, on_copy=lambda text: None)

        dialog = show_history()
        entry = self.workspace.record('Recent', 'Недавний', 'en', 'ru')
        self.assertIs(show_history(), dialog)
        tree = next(descendants(dialog, ttk.Treeview))
        self.assertIn(str(entry), tree.get_children())

    def test_history_can_filter_by_game_profile(self):
        self.workspace.record('Recent', 'Недавний', 'en', 'ru')
        entry = self.workspace.record('Save', 'Сохранить', 'en', 'ru', profile='Adventure')
        dialog = open_history(self.root, self.workspace, palette=_PALETTE,
                              on_open=lambda entry: None, on_copy=lambda text: None)
        picker = next(descendants(dialog, ttk.Combobox))
        picker.set('Adventure')
        picker.event_generate('<<ComboboxSelected>>')
        tree = next(descendants(dialog, ttk.Treeview))
        self.assertEqual(tree.get_children(), (str(entry),))
        self.assertEqual(tree.set(str(entry), 'profile'), 'Adventure')

    def test_opening_glossary_for_another_profile_shows_its_terms(self):
        self.workspace.set_glossary('new', [GlossaryEntry('Newest', 'Новый')])
        open_glossary(self.root, self.workspace, palette=_PALETTE, profile='old')
        dialog = open_glossary(self.root, self.workspace, palette=_PALETTE, profile='new')
        tree = next(descendants(dialog, ttk.Treeview))
        self.assertEqual(tree.item(tree.get_children()[0], 'values'), ('Newest', 'Новый'))
