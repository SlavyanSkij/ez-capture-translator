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
