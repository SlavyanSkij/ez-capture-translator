import threading
import unittest
from types import SimpleNamespace

import numpy as np
from PIL import Image

import engine


class TestTranslator(engine.Translator):
    def start(self, cancel_event=None):
        pass

    def stream(self, payload, cancel_event):
        text = payload['messages'][0]['content'].split('\n\n')[-1]
        yield {'choices': [{'delta': {'content': text.upper()}, 'finish_reason': 'stop'}]}


class LongTextTests(unittest.TestCase):
    def test_roundtrip_and_sentence_boundaries(self):
        for text in ['Hello world. ' * 500, 'Привет! ' * 600, '世界。' * 2000, 'a' * 5000]:
            parts = list(engine.translation_parts(text))
            self.assertEqual(''.join(p for _, p in parts), text)
            self.assertTrue(all(len(p.encode()) <= 2000 for translate, p in parts if translate))
            self.assertEqual(TestTranslator('.').translate(text), text.upper())

    def test_lists_code_links_stream_and_timing(self):
        text = '  1. Hello `abc`\r\n\r\n- See https://x.test/abc\n```py\nfoo()\n```\nEnd'
        expected = text.replace('Hello', 'HELLO').replace('See', 'SEE').replace('End', 'END')
        chunks, stats = [], []
        self.assertEqual(TestTranslator('.').translate(text, on_partial=chunks.append, on_stats=stats.append),
                         expected)
        self.assertEqual(chunks[-1], expected)
        self.assertEqual(len(stats), 1)
        self.assertGreaterEqual(stats[0]['seconds'], stats[0]['first_token_seconds'])

    def test_adjacent_dialogue_and_missing_lines(self):
        seen = []
        class Echo(TestTranslator):
            def _translate_part(self, part, *args, **kwargs):
                seen.append((part, kwargs['context']))
                return 'one' if '\n' in part else part
        self.assertEqual(Echo('.').translate('one\ntwo'), 'one\ntwo')
        self.assertEqual(seen[0][0], 'one\ntwo')
        self.assertTrue(engine.intact('Help https://x.org', 'См. https://x.org.'))
        self.assertFalse(engine.intact('Use {item}', 'Используй {вещь}'))
        self.assertEqual(TestTranslator('.').translate('Use {thing} $item %s'), 'USE {thing} $item %s')

    def test_large_lists_and_standalone_literals(self):
        for literal in ('{item}', '$item', '%USERPROFILE%', 'https://test.example/help', '\x60code\x60'):
            self.assertEqual(list(engine.document_parts(literal)), [(False, literal)])
        items = '\n'.join(f'{i}. Open the gate before dawn.' for i in range(120))
        parts = list(engine.document_parts(items))
        self.assertEqual(''.join(p for _, p in parts), items)
        self.assertLessEqual(sum(translate for translate, _ in parts), 3)
        link = 'https://example.org/' + 'a' * 2200
        text = 'Read this. ' * 171 + link + ' More text.'
        parts = list(engine.document_parts(text))
        self.assertEqual(''.join(p for _, p in parts), text)
        self.assertIn((False, link), parts)

    def test_named_variable_and_list_fallback(self):
        class Fixture(TestTranslator):
            def _translate_part(self, part, *args, **kwargs):
                if '\n' in part:
                    return 'incomplete'
                return part.replace('Equip {weapon}', 'Экипируйте {оружие}')
        text = '1. Equip {weapon}.\r\n2. Next.'
        self.assertEqual(Fixture('.').translate(text), '1. Экипируйте {weapon}.\r\n2. Next.')
        self.assertEqual(engine.restore_name('{a} {b}', '{x} {y}'), '{x} {y}')

    def test_truncation_and_context(self):
        contexts = []
        class Limited(TestTranslator):
            def _translate_part(self, part, *args, **kwargs):
                contexts.append(kwargs['context'])
                return 'short\n…' if len(part) > 400 else part
        text = 'Sentence one. ' * 188
        self.assertEqual(Limited('.').translate(text), text)
        self.assertTrue(any('Sentence' in ctx for ctx in contexts))

    def test_cancellation_and_limit(self):
        event = threading.Event()
        with self.assertRaises(engine.TranslationCancelled):
            TestTranslator('.').translate('one\ntwo', on_partial=lambda _: event.set(), cancel_event=event)
        with self.assertRaises(ValueError):
            TestTranslator('.').translate('a' * 60001)

    def test_padded_ocr_word_boxes(self):
        class Recognizer(engine.Recognizer):
            def __init__(self):
                pass

            def recognize_pixels(self, pixels, code):
                return SimpleNamespace(txts=('Hello,', 'world!'),
                                       boxes=np.array([[[1, 0], [163, 83]], [[139, 3], [301, 82]]]))

        self.assertEqual(Recognizer()(Image.new('RGB', (640, 100))), 'Hello, world!')

    def test_ocr_wraps(self):
        class Recognizer(engine.Recognizer):
            def __init__(self):
                pass

            def recognize_pixels(self, pixels, code):
                return SimpleNamespace(txts=('transla-', 'tion', '- item'),
                                       boxes=np.array([[[0, n], [50, n + 10]] for n in (0, 12, 24)]))

        self.assertEqual(Recognizer()(Image.new('RGB', (100, 50))), 'translation\n- item')
