"""Download and install code-only patches for the portable Windows build."""

import ctypes
import hashlib
import msvcrt
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
from tempfile import mkdtemp
from time import monotonic, sleep
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener
from zipfile import ZipFile


LAUNCHER = 'EZ Capture Translator.exe'
TRANSACTION = '.ez-update-transaction'
MODULE_NAME = re.compile(r'[a-z][a-z0-9_]*\.py')
DEVICE_NAMES = {'con', 'prn', 'aux', 'nul', *(f'{prefix}{i}' for prefix in ('com', 'lpt') for i in range(10))}
REQUIRED = {'app.pyw', 'app_update.py', 'release_notes.py', 'update_check.py'}
MAX_UNPACKED = 16 * 1024 * 1024
DOWNLOAD_HOSTS = {'github.com', 'release-assets.githubusercontent.com', 'objects.githubusercontent.com'}


def safe_path(path):
    """Reject Windows reparse points, including dangling links."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f'Недопустимая ссылка: {path.name}')


def lock_installation(root, timeout=0):
    path = root / '.ez-app.lock'
    safe_path(path)
    lock = path.open('a+b')
    deadline = monotonic() + timeout
    while True:
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            return lock
        except OSError:
            if monotonic() >= deadline:
                lock.close()
                raise RuntimeError('Закрой другой экземпляр EZ Capture Translator и повтори попытку.') from None
            sleep(0.1)


def portable_build(root):
    return (not (root / '.git').exists() and (root / LAUNCHER).is_file()
            and Path(sys.executable).resolve().parent == (root / 'python').resolve()
            and (root / 'python' / 'pythonw.exe').is_file())


def trusted_download(url):
    parsed = urlsplit(url)
    return parsed.scheme == 'https' and parsed.netloc in DOWNLOAD_HOSTS


class ReleaseRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not trusted_download(newurl):
            raise ValueError('GitHub перенаправил загрузку на неожиданный адрес.')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def module_name(name):
    return name == 'app.pyw' or (MODULE_NAME.fullmatch(name) is not None and name[:-3] not in DEVICE_NAMES)


def unpack_patch(archive, payload):
    payload.mkdir()
    with ZipFile(archive) as patch:
        entries = patch.infolist()
        names = {entry.filename for entry in entries}
        if (len(entries) != len(names) or not REQUIRED <= names
                or sum(entry.file_size for entry in entries) > MAX_UNPACKED):
            raise ValueError('Некорректный состав пакета обновления.')
        for entry in entries:
            mode = entry.external_attr >> 16
            if (not module_name(entry.filename) or entry.orig_filename != entry.filename
                    or stat.S_IFMT(mode) not in (0, stat.S_IFREG)):
                raise ValueError('Пакет содержит недопустимый файл.')
            data = patch.read(entry)
            compile(data, entry.filename, 'exec')
            (payload / entry.filename).write_bytes(data)


def prepare_patch(root, package, cancelled, progress):
    stage = Path(mkdtemp(prefix='.ez-update-', dir=root))
    try:
        if not trusted_download(package.url):
            raise ValueError('Недопустимый адрес пакета.')
        archive = stage / 'patch.zip'
        digest = hashlib.sha256()
        size = 0
        opener = build_opener(ReleaseRedirect())
        with opener.open(package.url, timeout=12) as response, archive.open('wb') as output:
            while not cancelled.is_set():
                block = response.read(64 * 1024)
                if not block:
                    break
                size += len(block)
                if size > package.size:
                    raise ValueError('Размер пакета не совпадает с указанным на GitHub.')
                digest.update(block)
                output.write(block)
                progress(size * 100 // package.size)
        if cancelled.is_set():
            return None
        if size != package.size or digest.hexdigest() != package.sha256:
            raise ValueError('Пакет не прошёл проверку размера и SHA-256.')
        unpack_patch(archive, stage / 'payload')
        archive.unlink()
        if not cancelled.is_set():
            return stage
        return None
    finally:
        if sys.exc_info()[0] or cancelled.is_set():
            shutil.rmtree(stage, ignore_errors=True)


def recover_patch(root):
    transaction = root / TRANSACTION
    if not transaction.exists():
        return
    safe_path(transaction)
    ready = transaction / 'ready'
    safe_path(ready)
    if ready.is_file():
        names = ready.read_text(encoding='ascii').splitlines()
        pending = transaction / 'pending'
        safe_path(pending)
        if not pending.is_dir() or not REQUIRED <= set(names) or any(not module_name(name) for name in names):
            raise ValueError(f'Повреждён журнал обновления: {transaction}')
        for name in reversed(names):
            if (pending / name).exists():
                continue  # This replacement never took place.
            target = root / name
            backup = transaction / name
            safe_path(target)
            safe_path(backup)
            if backup.exists():
                restored = transaction / 'restore.tmp'
                safe_path(restored)
                shutil.copyfile(backup, restored)
                os.replace(restored, target)
            else:
                target.unlink(missing_ok=True)
        ready.unlink()
    shutil.rmtree(transaction)


def install_patch(root, payload):
    transaction = root / TRANSACTION
    recover_patch(root)
    transaction.mkdir()
    try:
        names = sorted(file.name for file in payload.iterdir())
        if not REQUIRED <= set(names) or any(not module_name(name) for name in names):
            raise ValueError('Некорректный состав подготовленного обновления.')
        for name in names:
            target = root / name
            safe_path(target)
            if target.exists():
                shutil.copyfile(target, transaction / name)
        pending = transaction / 'pending'
        payload.rename(pending)
        journal = transaction / 'journal.tmp'
        journal.write_text('\n'.join(names), encoding='ascii')
        ready = transaction / 'ready'
        os.replace(journal, ready)
        for name in names:
            os.replace(pending / name, root / name)
        ready.unlink()
    finally:
        recover_patch(root)


def start_installer(root, stage):
    helper = stage / 'installer.py'
    shutil.copyfile(__file__, helper)
    return subprocess.Popen(
        [str(root / 'python' / 'pythonw.exe'), '-I', '-B', str(helper), str(root)],
        cwd=root, stdin=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW,
    )


def report_error(message):
    ctypes.windll.user32.MessageBoxW(None, message, 'EZ Capture Translator', 0x10)


def finish_update(root, stage):
    # EOF arrives when the old application process closes its end of the pipe.
    sys.stdin.buffer.read()
    try:
        try:
            with lock_installation(root, timeout=15):
                install_patch(root, stage / 'payload')
        finally:
            shutil.rmtree(stage, ignore_errors=True)
    except Exception as error:
        report_error(f'Не удалось установить обновление.\n{error}')
        if (root / TRANSACTION / 'ready').exists():
            return
    try:
        subprocess.Popen([str(root / LAUNCHER)], cwd=root)
    except OSError as error:
        report_error(f'Открой программу через {LAUNCHER}.\n{error}')


if __name__ == '__main__':
    finish_update(Path(sys.argv[1]), Path(__file__).resolve().parent)
