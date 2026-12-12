import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from workspace_data import (
    GlossaryEntry, WorkspaceData, build_prompt_context, cache_key, export_history,
    read_glossary, write_glossary,
)


class WorkspaceDataTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.database = self.folder / 'workspace.db'
        self.workspace = WorkspaceData(self.database)

    def test_reading_empty_workspace_does_not_create_storage(self):
        self.assertEqual(self.workspace.history(), [])
        self.assertEqual(self.workspace.glossary(), [])
        self.assertIsNone(self.workspace.get_cached('missing'))
        self.assertFalse(self.database.exists())

    def test_history_search_and_favorites_survive_reopening(self):
        first = self.workspace.record('HUD 10%', 'Интерфейс 10%', 'en', 'ru')
        self.workspace.record('Map', 'Карта', 'en', 'ru')
        self.workspace.set_favorite(first)
        reopened = WorkspaceData(self.database)
        self.assertEqual([entry.id for entry in reopened.history('ИНТЕРФЕЙС 10%')], [first])
        self.assertEqual([entry.id for entry in reopened.history(favorites_only=True)], [first])
        self.assertEqual(reopened.history('10_'), [])
        reopened.clear_history()
        self.assertEqual(self.workspace.history(), [])

    def test_existing_history_migrates_to_unassigned_profile(self):
        connection = sqlite3.connect(self.database)
        try:
            with connection:
                connection.executescript("""
                    CREATE TABLE history (
                        id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp REAL NOT NULL,
                        source TEXT NOT NULL, translation TEXT NOT NULL,
                        source_language TEXT NOT NULL, target_language TEXT NOT NULL, favorite INTEGER NOT NULL
                    );
                    INSERT INTO history (timestamp, source, translation, source_language, target_language, favorite)
                    VALUES (1000, 'Open', 'Открыть', 'en', 'ru', 1);
                """)
        finally:
            connection.close()
        self.workspace.record('Close', 'Закрыть', 'en', 'ru', profile='game')
        self.assertEqual(self.workspace.history_profiles(), ['', 'game'])
        self.assertEqual([(entry.id, entry.favorite, entry.profile)
                          for entry in self.workspace.history(profile='')], [(1, True, '')])
        self.assertEqual([entry.source for entry in self.workspace.history(profile='game')], ['Close'])
        self.assertEqual(len(self.workspace.history()), 2)

    def test_cache_keys_include_every_prompt_input(self):
        original = dict(text='Open', source_language='en', target_language='ru',
                        model='fast', profile='game', context='menu')
        key = cache_key(**original)
        self.workspace.put_cached(key, 'Открыть')
        for field in original:
            with self.subTest(field=field):
                changed = {**original, field: 'different'}
                self.assertIsNone(self.workspace.get_cached(cache_key(**changed)))
        self.assertEqual(WorkspaceData(self.database).get_cached(key), 'Открыть')
        self.workspace.clear_cache()
        self.assertIsNone(self.workspace.get_cached(key))

    def test_only_relevant_terms_are_added_to_context(self):
        terms = [GlossaryEntry('cat', 'кот'), GlossaryEntry('save', 'сохранить'),
                 GlossaryEntry('保存', 'сохранить')]
        context = build_prompt_context('Catalogue: SAVE 保存する', terms)
        self.assertIn('сохранить', context)
        self.assertIn('保存', context)
        self.assertNotIn('кот', context)
        self.assertEqual(build_prompt_context('catapult', terms), '')

    def test_glossary_round_trips_with_commas_and_is_scoped_to_profile(self):
        terms = [GlossaryEntry('Save, exit', 'Сохранить, выйти')]
        self.workspace.set_glossary('work', terms)
        self.assertEqual(WorkspaceData(self.database).glossary('work'), terms)
        self.assertEqual(self.workspace.glossary('game'), [])
        for extension in ('csv', 'json'):
            with self.subTest(extension=extension):
                path = self.folder / f'glossary.{extension}'
                write_glossary(path, terms)
                self.assertEqual(read_glossary(path), terms)

    def test_bad_glossary_import_is_rejected(self):
        path = self.folder / 'glossary.csv'
        path.write_text('foo,bar\na,b\n', encoding='utf-8')
        with self.assertRaises(ValueError):
            read_glossary(path)

    def test_json_glossary_requires_supported_schema(self):
        path = self.folder / 'glossary.json'
        write_glossary(path, [GlossaryEntry('Open', 'Открыть')])
        data = json.loads(path.read_text(encoding='utf-8'))
        data['version'] = 999
        path.write_text(json.dumps(data), encoding='utf-8')
        with self.assertRaises(ValueError):
            read_glossary(path)

    def test_srt_uses_chronological_relative_timestamps(self):
        self.workspace.record('Open', 'Открыть', 'en', 'ru', timestamp=1000)
        self.workspace.record('Close', 'Закрыть', 'en', 'ru', timestamp=1002.25)
        entries = self.workspace.history()
        path = self.folder / 'history.srt'
        export_history(path, entries)
        self.assertEqual(path.read_text(encoding='utf-8'),
                         '1\n00:00:00,000 --> 00:00:02,250\nОткрыть\n\n'
                         '2\n00:00:02,250 --> 00:00:06,250\nЗакрыть\n\n')
        path = self.folder / 'history.txt'
        export_history(path, entries)
        content = path.read_text(encoding='utf-8')
        self.assertIn('[1970-01-01 00:16:40 UTC] en → ru\nOpen\nОткрыть', content)
        self.assertLess(content.index('Open'), content.index('Close'))
