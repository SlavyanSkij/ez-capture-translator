import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest

from model_download import MODEL_FILENAME, download_model, find_model


CONTENT = b'pretend model weights'


class ModelHandler(BaseHTTPRequestHandler):
    range_start = None

    def do_GET(self):
        requested = self.headers.get('Range')
        start = int(requested.removeprefix('bytes=').removesuffix('-')) if requested else 0
        type(self).range_start = start
        self.send_response(206 if requested else 200)
        if requested:
            self.send_header('Content-Range', f'bytes {start}-{len(CONTENT) - 1}/{len(CONTENT)}')
        self.end_headers()
        self.wfile.write(CONTENT[start:])

    def log_message(self, *_):
        pass


class ModelDownloadTest(unittest.TestCase):
    def test_resumes_partial_and_installs_only_verified_file(self):
        with TemporaryDirectory() as folder, ThreadingHTTPServer(('127.0.0.1', 0), ModelHandler) as server:
            folder = Path(folder)
            partial = folder / f'{MODEL_FILENAME}.part'
            partial.write_bytes(CONTENT[:5])
            Thread(target=server.serve_forever, daemon=True).start()
            try:
                options = {'url': f'http://127.0.0.1:{server.server_port}', 'size': len(CONTENT)}
                path = download_model(folder, lambda _: None, Event(),
                                      sha256=hashlib.sha256(CONTENT).hexdigest(), **options)
                self.assertEqual(ModelHandler.range_start, 5)
                self.assertEqual(path.read_bytes(), CONTENT)
                self.assertEqual(find_model(folder), path)
                self.assertFalse(partial.exists())
                path.unlink()
                with self.assertRaisesRegex(RuntimeError, 'Контрольная сумма'):
                    download_model(folder, lambda _: None, Event(), sha256='0' * 64, **options)
                self.assertIsNone(find_model(folder))
                self.assertFalse(partial.exists())
            finally:
                server.shutdown()
