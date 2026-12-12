import json
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

from PIL import Image, ImageChops

from output_tools import align_lines, export_translation_image, speak_text


class OutputToolsTest(unittest.TestCase):
    def test_equal_line_counts_keep_dialogue_in_order(self):
        self.assertEqual(align_lines('One\nTwo', 'Один\nДва'), [('One', 'Один'), ('Two', 'Два')])

    def test_differing_line_counts_group_content_without_losing_words(self):
        self.assertEqual(align_lines('One\nTwo\n\nThree', 'Один и два\n\nТри'),
                         [('One\nTwo', 'Один и два'), ('Three', 'Три')])

    def test_save_png_includes_original_pixels_and_wrapped_translation(self):
        screenshot = Image.new('RGB', (480, 200), '#224466')
        translation = 'Это перевод с переносом строк. ' * 60
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'capture.png'
            export_translation_image(screenshot, translation, path)
            with Image.open(path) as output:
                self.assertEqual(output.format, 'PNG')
                self.assertEqual(output.getpixel((output.width // 2, 100)), (34, 68, 102))
                footer = output.crop((0, 250, output.width, output.height))
                blank = Image.new('RGB', footer.size, footer.getpixel((0, 0)))
                self.assertIsNotNone(ImageChops.difference(footer, blank).getbbox())
                self.assertGreater(output.height, 650)

    def test_speech_passes_translation_as_data_only(self):
        finished = Event()
        request = {}
        translation = 'Тест $(`"stuff`") <tag> 😀'

        def capture_stdin(input):
            request.update(json.loads(input))
            finished.set()

        with patch('output_tools.subprocess.Popen') as popen:
            popen.return_value.communicate.side_effect = capture_stdin
            self.assertIs(speak_text(translation, 'ru'), popen.return_value)
            self.assertTrue(finished.wait(2))
        self.assertEqual(request, {'text': translation, 'language': 'ru'})
        self.assertNotIn(translation, ' '.join(popen.call_args.args[0]))
        self.assertFalse(popen.call_args.kwargs.get('shell', False))
