import io
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import select
import threading
import unittest
from types import SimpleNamespace

from PIL import Image

import engine


class LocalTranslator(engine.Translator):
    def start(self, cancel_event=None):
        pass


class EngineFeaturesTest(unittest.TestCase):
    def test_sparse_screen_and_two_columns(self):
        import numpy as np
        from PIL import ImageDraw, ImageFont
        image = Image.new('RGB', (1920, 1080))
        ImageDraw.Draw(image).text((22, 1030), 'Find the hidden key', font=ImageFont.truetype('arial.ttf', 17))
        self.assertEqual(engine.Recognizer()(image, 'auto'), 'Find the hidden key')
        boxes = np.array([[[x, y], [x + 28, y + 10]] for y in (0, 20) for x in (0, 120)])
        self.assertEqual(engine.reading_order(boxes), [0, 2, 1, 3])
        self.assertEqual(engine.reading_order(boxes, True), [1, 3, 0, 2])

    def test_auto_ocr_keeps_short_caption_in_reading_order(self):
        from PIL import ImageDraw, ImageFont

        image = Image.new('RGB', (460, 65), '#252634')
        caption = 'Find the hidden key'
        ImageDraw.Draw(image).text((12, 32), caption, font=ImageFont.truetype('arial.ttf', 23),
                                   fill='white', anchor='lm')
        self.assertEqual(engine.Recognizer()(image, 'auto'), caption)

    def test_ocr_details_include_uncertain_parts_and_separate_columns(self):
        import numpy as np

        class FixtureRecognizer(engine.Recognizer):
            def __init__(self):
                pass

            def recognize_pixels(self, pixels, code):
                return SimpleNamespace(
                    txts=('Open', 'the map', 'Cancel'), scores=(0.99, 0.72, 0.91),
                    boxes=np.array([[[0, 0], [24, 0], [24, 12], [0, 12]],
                                    [[29, 1], [70, 1], [70, 13], [29, 13]],
                                    [[110, 0], [144, 0], [144, 12], [110, 12]]]))

        recognizer = FixtureRecognizer()
        image = Image.new('RGB', (160, 25))
        details = recognizer.recognize_details(image)
        self.assertEqual(details.text, 'Open the map\nCancel')
        self.assertEqual(details.uncertain, ('the map',))
        self.assertEqual(recognizer(image), details.text)

    def test_ocr_retries_overlapping_boxes_at_native_size(self):
        import numpy as np

        class FixtureRecognizer(engine.Recognizer):
            def __init__(self):
                self.widths = []

            def recognize_pixels(self, pixels, code):
                width = pixels.shape[1]
                self.widths.append(width)
                if width > 200:
                    return SimpleNamespace(
                        txts=('Open the map and fi', 'I find the village.'),
                        boxes=np.array([[[10, 4], [150, 4], [150, 34], [10, 34]],
                                        [[130, 6], [258, 6], [258, 32], [130, 32]]]))
                return SimpleNamespace(txts=('Open the map and find the village.',),
                                       boxes=np.array([[[5, 2], [95, 2], [95, 14], [5, 14]]]))

        recognizer = FixtureRecognizer()
        self.assertEqual(recognizer(Image.new('RGB', (100, 25))), 'Open the map and find the village.')
        self.assertEqual(recognizer.widths, [300, 100])

    def start_server(self, handle):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                handle(self, payload)

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        worker = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.02}, daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        translator = LocalTranslator('.')
        translator.address = f'http://127.0.0.1:{server.server_port}'
        return translator

    def test_stream_hides_thinking_and_reports_timing(self):
        received = []

        def respond(handler, payload):
            received.append(payload)
            handler.send_response(200)
            handler.send_header('Content-Type', 'text/event-stream')
            handler.end_headers()
            for content in ('<thi', 'nk>secret', '</think>При', 'вет'):
                data = {'choices': [{'delta': {'content': content}, 'finish_reason': None}]}
                handler.wfile.write(f'data: {json.dumps(data)}\n\n'.encode())
            handler.wfile.write(b'data: {"choices":[{"delta":{},"finish_reason":"length"}],'
                                b'"timings":{"predicted_per_second":12.5}}\n\ndata: [DONE]\n\n')

        translator = self.start_server(respond)
        partials, stats = [], []
        result = translator.translate('Hi', on_partial=partials.append, on_stats=stats.append,
                                      context='В меню игры', style='Кратко')
        self.assertEqual(result, 'Привет\n…')
        self.assertEqual(partials, ['При', 'Привет'])
        self.assertEqual(stats[0]['tokens_per_second'], 12.5)
        self.assertGreaterEqual(stats[0]['seconds'], stats[0]['first_token_seconds'])
        self.assertTrue(received[0]['stream'])
        prompt = received[0]['messages'][0]['content']
        self.assertTrue(prompt.endswith('\n\nHi'))
        self.assertIn('В меню игры', prompt)
        self.assertIn('Кратко', prompt)

    def test_cancel_closes_socket_while_waiting_for_headers(self):
        cancel = threading.Event()
        disconnected = threading.Event()

        def respond(handler, _):
            cancel.set()
            ready, _, _ = select.select([handler.connection], [], [], 2)
            if ready and handler.connection.recv(1) == b'':
                disconnected.set()

        translator = self.start_server(respond)
        with self.assertRaises(engine.TranslationCancelled):
            translator.translate('Hi', cancel_event=cancel)
        self.assertTrue(disconnected.wait(2))

    def test_backend_launch_options_never_fall_back_in_gpu_mode(self):
        self.assertEqual(engine.Translator('.', backend='gpu', gpu_layers=17).backend_options(),
                         [['-ngl', '17']])
        self.assertEqual(engine.Translator('.', backend='cpu', gpu_layers=17).backend_options(),
                         [['-ngl', '0', '--device', 'none']])
        self.assertEqual(engine.Translator('.').backend_options(),
                         [['-ngl', 'auto'], ['-ngl', '0', '--device', 'none']])

    def test_thread_cap_applies_to_prompt_and_generation_on_every_backend(self):
        translator = engine.Translator('.', cpu_threads=4)
        self.assertEqual(translator.backend_options(), [
            ['-ngl', 'auto', '-t', '4', '-tb', '4'],
            ['-ngl', '0', '--device', 'none', '-t', '4', '-tb', '4'],
        ])

    def test_detected_gpu_layer_count_keeps_total_model_layers(self):
        result, ready = [], threading.Event()
        with io.BytesIO(b'load_tensors: offloaded 8/34 layers to GPU\n') as log:
            engine.read_gpu_layers(log, result, ready)
        self.assertTrue(ready.is_set())
        self.assertEqual(result, [(8, 34)])

    def test_ocr_modes_prepare_pixels(self):
        class PixelRecognizer(engine.Recognizer):
            def __init__(self):
                pass

            def recognize_pixels(self, pixels, code):
                self.pixels = pixels

        recognizer = PixelRecognizer()
        image = Image.new('RGB', (12, 12), (15, 60, 120))
        recognizer(image)
        normal_size = recognizer.pixels.shape
        recognizer(image, mode='invert')
        self.assertSequenceEqual(recognizer.pixels[0, 0].tolist(), [135, 195, 240])
        recognizer(image, mode='contrast')
        self.assertEqual(len(set(recognizer.pixels[0, 0])), 1)
        recognizer(image, mode='upscale')
        self.assertGreater(recognizer.pixels.shape[0], normal_size[0])

    def test_protected_item_check_reports_exact_counted_changes(self):
        source = '[E] [Ctrl+Space] [Quest Journal] <b>{0}</b> {0} %s ${player} Lv. 20 +15%'
        translation = '[E] [Ctrl+Space] [Журнал заданий] <b>{0}</b> %s ${player} Ур. 21 +5%'
        self.assertEqual(engine.protected_translation_items(source, translation), ['{0}', '20', '+15%'])

    def test_protected_item_check_keeps_changed_keys_markup_and_format_tokens(self):
        source = '[F12] [Space] <span class="amount">%1$d</span> 20 20.5'
        translation = '[F11] [Пробел] <span>%1$s</span> 200 20.5'
        self.assertEqual(engine.protected_translation_items(source, translation),
                         ['[F12]', '[Space]', '<span class="amount">', '%1$d', '20'])


if __name__ == '__main__':
    unittest.main()
