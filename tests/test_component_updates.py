from base64 import b64decode
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch
from urllib.request import Request
from zipfile import ZipFile

from app_update import (LAUNCHER, REQUIRED, STARTUP_TOKEN, TRANSACTION, ReleaseRedirect, confirm_startup,
                        install_patch, launch_trial, prepare_patch, recover_patch)
from update_check import (RELEASES_URL, UpdateOffer, UpdatePackage, available_package,
                          check_for_update, patch_name)
from update_components import signed_package, unpack_component, verify_signature


def archive(files):
    buffer = BytesIO()
    with ZipFile(buffer, 'w') as package:
        for name, data in files.items():
            package.writestr(name, data)
    return buffer.getvalue()


class MetadataTests(unittest.TestCase):
    def test_metadata_redirect_never_downloads_the_asset_or_leaves_github(self):
        request = Request(RELEASES_URL + '/latest', method='HEAD')
        handler = ReleaseRedirect()
        redirected = handler.redirect_request(request, None, 302, '', {}, RELEASES_URL + '/tag/v1.0')
        self.assertEqual(redirected.get_method(), 'HEAD')
        with self.assertRaises(ValueError):
            handler.redirect_request(request, None, 302, '', {}, 'http://github.com/download')

    def test_limit_falls_back_to_size_and_exact_sidecar(self):
        name = patch_name('1.0')
        for filename in (name, 'other.zip'):
            tag = BytesIO()
            tag.geturl = lambda: f'{RELEASES_URL}/tag/v1.0'
            sidecar = BytesIO(f'{"a" * 64}  {filename}\n'.encode())
            head = BytesIO()
            head.headers = {'Content-Length': '89153'}
            with patch('update_check.urlopen', side_effect=OSError), patch(
                    'update_check.release_asset', side_effect=[tag, sidecar, head]):
                offer = check_for_update('0.30')
            self.assertEqual(offer.version, '1.0')
            if filename == name:
                self.assertEqual(offer.package.size, 89153)
                self.assertFalse(offer.package.signed)
            else:
                self.assertIsNone(offer.package)

    def test_pin_prohibits_unsigned_downgrade(self):
        offer = UpdateOffer('1.0', UpdatePackage('https://github.com/x', 12, 'a' * 64))
        with patch('update_check.PUBLISHER_KEY', b'pin'), patch('update_check.small_asset', return_value=b'bad'):
            self.assertIsNone(available_package(offer, '0.30').package)

    def test_windows_signature_verification(self):
        # Public test vector only. The ephemeral test private key was discarded.
        key = b64decode(
            'UlNBMQAIAAADAAAAAAEAAAAAAAAAAAAAAQABwxR6f+tl3ZadMBAJmfagz9Sy70Ej4wZAc976M8hYz2sO740xGRxYLUQb9w8l'
            'n6sbdM7C/e8YljjvcAyybcBkDR8c0KFSLDJapkss0QWf4YFBfKTk7AgnjbFat5rOVOgytjvcJ68JnbbdMp2SZYZizdEb6BOL7'
            'ZP1qiPac7bvFJlTBeia4X+8zxIWn9IYWMyRhAL2MCwNjHus65Pd6iiTVW3MMwxK3PvJhNPChJUG0VLF5kRkvL0HHg1OKUK3'
            'tn77yqEs+l4ClFkqugy0aTVjfc3wUY3sA5Ijn7BTkEbQGtbSH0jbusENLmQG/FuTqaVOE8jcYr+8mMQ22fatqppUiQ==')
        signature = b64decode(
            'W8OSpMwEZ+GBwT02DTAHt01DBQ8Fm2qEYggWgMbnH9ec3Te8ph0KfKhhtbmu/0eozFXYw5pfwhPRHr2C7yW/XWn++zBVKLKf'
            '0ASft1JT0QQPS/3fVL8D3t2z12Ed8eOwXv/9gl5i9obRaC8SvcqZf8RmOWHyZKdI32cGAHSHYtEQgfV77KQtZiovdxGqffd2'
            'QukP/VLuUTFEyRgi9eQXMbOCSJ5mLC0m9+Vx+jf0anbgDLBdWxUXhbBxk7abmEDtlqmbUR4A0RWXrpsPQHQUhWI+bSVRR3ym'
            'vuGsokIyfxuX9JNJhL07icSAIl9tigr9UsaaP+JArloDQ7ryhpz7AA==')
        verify_signature(b'EZ isolated signature check', signature, key)
        with self.assertRaises(ValueError):
            verify_signature(b'changed', signature, key)


class ComponentTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        for name in REQUIRED | {LAUNCHER, 'settings.json', 'translations.sqlite3', 'example.gguf'}:
            (self.root / name).write_bytes(b'old')
        (self.root / 'release_notes.py').write_text('RELEASES = [("1.0", "previous")]')
        for directory in ('runner', 'python'):
            (self.root / directory).mkdir()
            (self.root / directory / 'old.dll').write_bytes(b'old')
        files = dict.fromkeys(REQUIRED, b'# new')
        files['release_notes.py'] = b'RELEASES = [("1.2", "new")]'
        self.items = {'code': archive(files), 'runner': archive({'runner/llama-server.exe': b'new'}),
                      'launcher': archive({LAUNCHER: b'new'})}
        self.manifest = {'schema': 1, 'platform': 'windows-x64', 'base': '1.0', 'version': '1.2',
                         'components': {name: {'size': len(data), 'sha256': sha256(data).hexdigest()}
                                        for name, data in self.items.items()}}

    def package(self, **overrides):
        with patch('update_components.verify_signature'):
            return signed_package(json.dumps({**self.manifest, **overrides}), b'sig', b'key', '1.0', '1.2')

    def prepare(self):
        opener = Mock()
        opener.open.side_effect = [BytesIO(data) for data in self.items.values()]
        with patch('app_update.build_opener', return_value=opener), patch('update_check.PUBLISHER_KEY', b'pin'):
            stage = prepare_patch(self.root, self.package(), Event(), Mock())
        self.assertEqual(opener.open.call_count, 3)  # No Python download for this base.
        return stage / 'payload'

    def test_incompatible_manifest_and_wrong_code_version(self):
        self.assertNotIn(patch_name('1.2'), self.package().url)
        for options in ({'base': '0.30'}, {'version': '1.3'}, {'platform': 'linux'}, {'schema': 2},
                        {'components': {'settings.json': {}}}):
            with self.assertRaises(ValueError):
                self.package(**options)
        (self.root / 'release_notes.py').write_text('RELEASES = [("1.2", "previous")]')
        with self.assertRaisesRegex(ValueError, 'Версия'):
            self.prepare()

    def test_path_escape_rejected(self):
        for index, name in enumerate(('runner/../settings.json', 'runner/aux.dat', 'runner/file:stream',
                                      'python/file', 'runner/X.', 'runner/LLAMA-SERVER.EXE')):
            data = archive({'runner/llama-server.exe': b'new', name: b'invalid'})
            with self.assertRaises(ValueError):
                unpack_component(BytesIO(data), self.root / str(index), 'runner', Event())
        self.assertEqual((self.root / 'settings.json').read_bytes(), b'old')

    def test_successful_start_commits_changed_components(self):
        install_patch(self.root, self.prepare(), components=True, trial='token')
        with patch.dict(os.environ, {STARTUP_TOKEN: 'token'}):
            self.assertFalse(recover_patch(self.root))
            confirm_startup(self.root)
        self.assertFalse(recover_patch(self.root))
        self.assertEqual((self.root / 'runner/llama-server.exe').read_bytes(), b'new')
        self.assertEqual((self.root / LAUNCHER).read_bytes(), b'new')
        for name in ('python/old.dll', 'settings.json', 'translations.sqlite3', 'example.gguf'):
            self.assertEqual((self.root / name).read_bytes(), b'old')

    def test_disappearing_journal_is_not_a_success_signal(self):
        with patch('app_update.subprocess.Popen'), self.assertRaises(RuntimeError):
            launch_trial(self.root, 'token', timeout=0)

    def test_failed_launch_or_interruption_restores_every_component(self):
        payload = self.prepare()
        (payload / 'python').mkdir()
        (payload / 'python/new.dll').write_bytes(b'new')
        install_patch(self.root, payload, components=True, trial='token')
        with patch('app_update.subprocess.Popen'), self.assertRaises(RuntimeError):
            launch_trial(self.root, 'token', timeout=0)
        self.assertTrue(recover_patch(self.root))
        for name in ('python/old.dll', 'runner/old.dll', 'app.pyw', LAUNCHER, 'settings.json', 'example.gguf'):
            self.assertEqual((self.root / name).read_bytes(), b'old')
        self.assertFalse((self.root / TRANSACTION).exists())
        self.assertFalse((self.root / 'python/new.dll').exists())

    def test_interruption_between_directory_moves(self):
        replace = os.replace

        def fail(source, target):
            if source.name == 'runner':
                raise PermissionError('locked')
            replace(source, target)

        payload = self.prepare()
        with patch('app_update.os.replace', side_effect=fail), self.assertRaises(PermissionError):
            install_patch(self.root, payload, components=True)
        self.assertEqual((self.root / 'runner/old.dll').read_bytes(), b'old')
        self.assertEqual((self.root / LAUNCHER).read_bytes(), b'old')
