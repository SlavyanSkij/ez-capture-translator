import base64
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from PIL import Image

import engine
import vision


class VisionTests(unittest.TestCase):
    def test_hash_rejected_before_switching_server(self):
        with TemporaryDirectory() as folder, patch.object(vision, 'VISION_BYTES', 4):
            path = Path(folder) / vision.VISION_NAME
            self.assertFalse(vision.vision_available(folder))
            path.write_bytes(b'GGUF')
            translator = engine.Translator(folder)
            with patch.object(translator, 'stop_process') as stop:
                with self.assertRaisesRegex(RuntimeError, 'Контрольная сумма'):
                    translator.translate_image(Image.new('RGB', (30, 30)), 'en', 'ru')
                stop.assert_not_called()

    def test_cancellation_precedes_image_conversion(self):
        stop = Event()
        stop.set()
        with self.assertRaises(engine.TranslationCancelled):
            engine.Translator('.').translate_image(None, 'auto', 'ru', cancel_event=stop)

    def test_projector_payload_and_stream(self):
        translator = engine.Translator('.')
        image = Image.new('RGB', (2560, 1440))
        image.info['icc_profile'] = b'private'
        deltas = []
        events = iter([{'choices': [{'delta': {'content': 'Привет'}, 'finish_reason': 'stop'}]}])
        with patch.object(engine, 'verified_projector', return_value=Path('test.gguf')), \
                patch.object(translator, 'start_process') as start, \
                patch.object(translator, 'stream', return_value=(e for e in events)) as stream:
            result = translator.translate_image(image, 'it', 'ru', on_partial=deltas.append)
        self.assertEqual(result, 'Привет')
        self.assertEqual(deltas, [result])
        start.assert_called_once_with(None, Path('test.gguf'))
        content = stream.call_args.args[0]['messages'][0]['content']
        self.assertIn(engine.TRANSLATION_LANGUAGES['ru'][1], content[0]['text'])
        self.assertIn(engine.TRANSLATION_LANGUAGES['it'][1], content[0]['text'])
        data = content[1]['image_url']['url'].split(',', 1)[1]
        with Image.open(BytesIO(base64.b64decode(data))) as decoded:
            self.assertEqual(decoded.size, (1280, 720))
            self.assertNotIn('icc_profile', decoded.info)
