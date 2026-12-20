import unittest

from languages import (AUTO, TRANSLATION_LANGUAGES, detect_language, normalize_language,
                       normalize_target_language, resolve_direction, resolve_target)


class LanguageCoverageTests(unittest.TestCase):
    def test_direction_for_each_input(self):
        russian = 'Сегодня прекрасная погода и я хочу пойти гулять.'
        self.assertEqual(resolve_direction(AUTO, 'ru', russian), ('ru', 'en'))
        self.assertEqual(resolve_direction(AUTO, 'ru', 'Да')[1], 'en')
        self.assertEqual(resolve_direction(AUTO, 'ru', 'Good morning, how are you today?')[1], 'ru')
        self.assertEqual(resolve_direction(AUTO, 'ru', 'Україна')[1], 'ru')
        self.assertEqual(resolve_direction(AUTO, 'fr', russian)[1], 'fr')
        self.assertEqual(resolve_direction('uk', 'ru', russian), ('uk', 'ru'))
        self.assertEqual(resolve_direction(AUTO, 'ru', russian, 'ru'), ('ru', 'en'))

    def test_short_and_mixed_cyrillic_directions(self):
        for text in ['Привет', 'Спасибо', 'Да', 'Привeт!', 'Cпасибо 42!', 'Как дела?', 'Привет, мир!', 'Благодаря тебе я победил.']:
            self.assertEqual(resolve_direction(AUTO, 'ru', text), ('ru', 'en'), text)
        for text in ['Дякую', 'Привіт', 'Дякую за допомогу', 'Дзякуй', 'Прывітанне, як справы?',
                     'Невядомы тэкст', 'Здравейте', 'Сәлем', 'Хвала', 'Hello', 'Hi', '🙂 42!', 'Җ', 'Hello, world! Да']:
            self.assertEqual(resolve_direction(AUTO, 'ru', text)[1], 'ru', text)
        self.assertEqual(resolve_target(AUTO, AUTO, 'жжж'), 'ru')
        self.assertEqual(resolve_direction('ru', 'de', 'Дякую'), ('ru', 'de'))

    def test_inventory(self):
        names, prompts = zip(*TRANSLATION_LANGUAGES.values())
        self.assertEqual(len(TRANSLATION_LANGUAGES), 150)
        self.assertEqual(len(set(names)), 150)
        self.assertEqual(len(set(prompts)), 150)
        for code in TRANSLATION_LANGUAGES:
            self.assertEqual(normalize_language(code), code)
            self.assertEqual(normalize_target_language(code), code)
        for invalid in (None, [], 'invalid'):
            self.assertEqual(normalize_language(invalid), AUTO)
            self.assertEqual(normalize_target_language(invalid), 'ru')

    def test_scripts_and_variants(self):
        for text, code in [('ภาษาไทย', 'th'), ('Καλημέρα', 'el'), ('שלום', 'he'),
                           ('こんにちは', 'ja'), ('안녕하세요', 'ko'), ('你好', 'zh'),
                           ('Україна', 'uk'), ('Հայերեն', 'hy'), ('മലയാളം', 'ml'),
                           ('Dzień dobry, jak się dzisiaj czujesz?', 'pl'),
                           ('https://example.com 123', AUTO)]:
            with self.subTest(text=text):
                self.assertEqual(detect_language(text), code)

    def test_short_russian_text_keeps_automatic_direction(self):
        text = 'Привет, мир!'
        self.assertEqual(resolve_target(AUTO, detect_language(text), text), 'en')
        self.assertEqual(resolve_target(AUTO, 'uk', 'Україна'), 'ru')

    def test_short_confident_ocr_and_empty_fallback(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from engine import Recognizer
        recognizer = Recognizer.__new__(Recognizer)
        recognizer.ocr = Mock()
        recognizer.ocr.preprocess_img.return_value = (None, None)
        recognizer.ocr.detect_and_crop.return_value = ([], None)
        recognizer.ocr.build_final_output.side_effect = lambda *args: args[3].txts
        recognizer.ocr.recognize_txt.return_value = SimpleNamespace(txts=['Yes'], scores=[.99])
        recognizer.specialist = Mock()
        self.assertEqual(recognizer.recognize_pixels(None, AUTO), ['Yes'])
        recognizer.specialist.assert_not_called()
        recognizer.ocr.recognize_txt.return_value = SimpleNamespace(txts=[], scores=[])
        recognizer.specialist.return_value.recognize_txt.return_value = SimpleNamespace(txts=['Мир'], scores=[.96])
        self.assertEqual(recognizer.recognize_pixels(None, AUTO), ['Мир'])
