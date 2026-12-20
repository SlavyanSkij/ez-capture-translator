from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

from app_update import REQUIRED, TRANSACTION, install_patch, lock_installation, prepare_patch, recover_patch, unpack_patch
from update_check import PROJECT, UpdatePackage, check_for_update, latest_version, patch_name, release_url, update_offer


class UpdateCheckTest(unittest.TestCase):
    def test_latest_release_and_network_failure_are_distinct(self):
        with patch('update_check.urlopen', return_value=BytesIO(b'{"tag_name":"v0.30"}')):
            self.assertIsNone(check_for_update('0.31'))
        with patch('update_check.urlopen', side_effect=OSError), patch(
                'update_check.release_asset', side_effect=OSError), self.assertRaises(RuntimeError):
            check_for_update('0.31')

    def test_only_newer_stable_releases_are_offered(self):
        for tag in ('v0.22', 'v0.22.1', 'v1.0'):
            self.assertEqual(latest_version({'tag_name': tag}, '0.21'), tag[1:])
        for tag in ('v0.21.0', 'v0.0.19', 'v0.22-beta', 'invalid', None):
            self.assertIsNone(latest_version({'tag_name': tag}, '0.21'))
        self.assertIsNone(latest_version({'tag_name': 'v0.80', 'draft': True}, '0.21'))
        self.assertIsNone(latest_version({'tag_name': 'v0.80', 'prerelease': True}, '0.21'))

    def test_release_links_only_point_to_the_projects_github(self):
        self.assertEqual(
            release_url('0.22'), 'https://github.com/SlavyanSkij/ez-capture-translator/releases/tag/v0.22'
        )
        self.assertIsNone(release_url('https://elsewhere.invalid'))

    def test_only_exact_verified_release_asset_can_be_installed(self):
        name = patch_name('0.31')
        url = f'https://github.com/{PROJECT}/releases/download/v0.31/{name}'
        asset = {'name': name, 'browser_download_url': url, 'size': 100, 'state': 'uploaded',
                 'digest': f'sha256:{"a" * 64}'}
        release = {'tag_name': 'v0.31', 'assets': [asset]}
        self.assertEqual(update_offer(release, '0.30').package, UpdatePackage(url, 100, 'a' * 64))
        for overrides in ({'digest': None}, {'size': True}, {'browser_download_url': url + '?other'},
                          {'name': 'Source code.zip'}, {'state': 'new'}):
            release['assets'] = [{**asset, **overrides}]
            self.assertIsNone(update_offer(release, '0.30').package)


class PatchTest(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)

    def archive(self, extra=None):
        data = BytesIO()
        with ZipFile(data, 'w') as archive:
            for name in REQUIRED | {'new_module.py'}:
                archive.writestr(name, 'RELEASES = [("1.0", "new")]\n' if name == 'release_notes.py'
                                 else 'VERSION = "new"\n')
            if extra:
                archive.writestr(extra, '')
        return data.getvalue()

    def prepare(self, data, digest, cancelled=None):
        package = UpdatePackage(f'https://github.com/{PROJECT}/releases/download/v1.0/{patch_name("1.0")}',
                                len(data), digest)
        opener = Mock()
        opener.open.return_value = BytesIO(data)
        (self.root / 'release_notes.py').write_text('RELEASES = [("0.30", "old")]')
        with patch('app_update.build_opener', return_value=opener):
            return prepare_patch(self.root, package, cancelled or Event(), Mock())

    def test_verified_patch_updates_code_and_preserves_user_files(self):
        data = self.archive()
        stage = self.prepare(data, sha256(data).hexdigest())
        original = ['settings.json', 'translations.sqlite3', 'index-translate-9b-q6_k.gguf']
        (self.root / 'app.pyw').write_bytes(b'old')
        for name in original:
            (self.root / name).write_bytes(b'keep')
        install_patch(self.root, stage / 'payload')
        self.assertEqual((self.root / 'new_module.py').read_text(), 'VERSION = "new"\n')
        self.assertEqual((self.root / 'app.pyw').read_text(), 'VERSION = "new"\n')
        self.assertTrue(all((self.root / name).read_bytes() == b'keep' for name in original))
        self.assertFalse((self.root / TRANSACTION).exists())

    def test_digest_mismatch_and_cancel_leave_no_staging(self):
        data = self.archive()
        with self.assertRaisesRegex(ValueError, 'SHA-256'):
            self.prepare(data, '0' * 64)
        cancelled = Event()
        cancelled.set()
        self.assertIsNone(self.prepare(data, sha256(data).hexdigest(), cancelled))
        self.assertEqual(list(self.root.iterdir()), [self.root / 'release_notes.py'])

    def test_rejects_non_application_paths(self):
        for index, name in enumerate(('../escape.py', 'translations.sqlite3', 'APP_UPDATE.py', 'nul.py')):
            with self.subTest(name=name), self.assertRaises(ValueError):
                unpack_patch(BytesIO(self.archive(name)), self.root / str(index))

    def test_partial_install_rolls_back_replacements_and_new_files(self):
        from os import replace

        data = self.archive()
        stage = self.prepare(data, sha256(data).hexdigest())
        for name in REQUIRED:
            (self.root / name).write_bytes(b'old')

        def fail_on_last_file(source, destination):
            if source.parent.name == 'pending' and source.name == 'update_check.py':
                raise PermissionError('locked file')
            return replace(source, destination)

        with patch('app_update.os.replace', side_effect=fail_on_last_file):
            with self.assertRaisesRegex(PermissionError, 'locked file'):
                install_patch(self.root, stage / 'payload')
        self.assertFalse((self.root / 'new_module.py').exists())
        self.assertFalse((self.root / TRANSACTION).exists())
        self.assertTrue(all((self.root / name).read_bytes() == b'old' for name in REQUIRED))

    def test_one_instance_per_installation(self):
        with lock_installation(self.root), self.assertRaises(RuntimeError):
            lock_installation(self.root)
        with lock_installation(self.root):
            pass

    def test_interrupted_transaction_recovers_on_next_start(self):
        transaction = self.root / TRANSACTION
        pending = transaction / 'pending'
        pending.mkdir(parents=True)
        (transaction / 'ready').write_text('\n'.join(sorted(REQUIRED)), encoding='ascii')
        (transaction / 'app.pyw').write_bytes(b'old')
        (self.root / 'app.pyw').write_bytes(b'new')
        for name in REQUIRED - {'app.pyw'}:
            (pending / name).write_bytes(b'pending')
            (self.root / name).write_bytes(b'untouched')
        recover_patch(self.root)
        self.assertEqual((self.root / 'app.pyw').read_bytes(), b'old')
        self.assertEqual((self.root / 'app_update.py').read_bytes(), b'untouched')
        self.assertFalse(transaction.exists())
