"""Download, install and recover portable Windows updates."""

import ctypes
import hashlib
import msvcrt
import os
from pathlib import Path
import re
import secrets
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
DIRECTORIES = {'python', 'runner'}
STARTUP_TOKEN = 'EZ_UPDATE_STARTUP'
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
    lock.seek(0)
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
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None and req.get_method() == 'HEAD':
            # urllib otherwise turns a metadata-only lookup into a ZIP download.
            redirected.method = 'HEAD'
        return redirected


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


def download_archive(package, archive, cancelled, progress):
    if not trusted_download(package.url):
        raise ValueError('Недопустимый адрес пакета.')
    digest = hashlib.sha256()
    size = 0
    opener = build_opener(ReleaseRedirect())
    with opener.open(package.url, timeout=12) as response, archive.open('xb') as output:
        while not cancelled.is_set():
            block = response.read(64 * 1024)
            if not block:
                break
            size += len(block)
            if size > package.size:
                raise ValueError('Размер пакета не совпадает с указанным на GitHub.')
            digest.update(block)
            output.write(block)
            progress(size)
    if not cancelled.is_set() and (size != package.size or digest.hexdigest() != package.sha256):
        raise ValueError('Пакет не прошёл проверку размера и SHA-256.')


def code_version(folder):
    import ast

    tree = ast.parse((folder / 'release_notes.py').read_bytes())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'RELEASES'
                                                for t in node.targets):
            try:
                return ast.literal_eval(node.value)[0][0]
            except (TypeError, IndexError, KeyError, ValueError):
                break
    raise ValueError('В пакете не указана версия программы.')


def prepare_patch(root, package, cancelled, progress):
    from update_check import PUBLISHER_KEY, RELEASES_URL, patch_name, version_key

    if (PUBLISHER_KEY and not package.signed) or (package.components and not (PUBLISHER_KEY and package.signed)):
        raise ValueError('Для установки нужна подпись издателя.')
    stage = Path(mkdtemp(prefix='.ez-update-', dir=root))
    try:
        payload = stage / 'payload'
        archive = stage / 'patch.zip'
        completed = 0
        total = package.size + sum(item.size for item in package.components)
        previous = -1

        def report(size):
            nonlocal previous
            percent = (completed + size) * 95 // total
            if percent != previous:
                previous = percent
                progress(percent)

        for item in (package, *package.components):
            download_archive(item, archive, cancelled, report)
            if cancelled.is_set():
                return None
            if item is package:
                unpack_patch(archive, payload)
                version = code_version(payload)
                installed = code_version(root)
                filename = f'EZ-Capture-Translator-{version}-code.zip' if package.signed else patch_name(version)
                if (not version_key(version) or not version_key(installed)
                        or (package.base is not None and package.base != installed)
                        or version_key(version) <= version_key(installed)
                        or package.url != f'{RELEASES_URL}/download/v{version}/{filename}'):
                    raise ValueError('Версия кода не соответствует обновлению.')
            else:
                from update_components import unpack_component
                unpack_component(archive, payload, item.name, cancelled)
            archive.unlink()
            completed += item.size
            if cancelled.is_set():
                return None
        if (payload / 'python').is_dir():
            from update_components import copy_recovery_python
            copy_recovery_python(root, stage)
        if package.components:
            (stage / '.components').touch()
        progress(100)
        if not cancelled.is_set():
            return stage
        return None
    finally:
        if sys.exc_info()[0] or cancelled.is_set():
            shutil.rmtree(stage, ignore_errors=True)


def trial_start(transaction):
    token = os.environ.get(STARTUP_TOKEN)
    if not token or not re.fullmatch('[a-zA-Z0-9]{1,64}', token):
        return False
    expected = transaction / 'token'
    safe_path(expected)
    return expected.is_file() and expected.read_text(encoding='ascii') == token


def confirm_startup(root):
    """Commit only when the new application has constructed its main window."""
    transaction = root / TRANSACTION
    if trial_start(transaction):
        token = os.environ.pop(STARTUP_TOKEN)
        # One atomic rename commits the transaction and acknowledges this exact launch.
        os.replace(transaction / 'ready', transaction / ('confirmed-' + token))


def recovery_stage(root):
    marker = root / TRANSACTION / 'helper'
    safe_path(marker)
    if not marker.is_file():
        return None
    name = marker.read_text(encoding='ascii')
    if not re.fullmatch(r'\.ez-update-[a-z0-9_]{8}', name):
        raise ValueError('Повреждён путь помощника обновления.')
    stage = root / name
    safe_path(stage)
    return stage


def recover_patch(root):
    transaction = root / TRANSACTION
    if not transaction.exists():
        return False
    safe_path(transaction)
    ready = transaction / 'ready'
    safe_path(ready)
    changed = ready.is_file()
    if changed and trial_start(transaction):
        return False
    helper = recovery_stage(root)
    if changed:
        names = ready.read_text(encoding='ascii').splitlines()
        pending = transaction / 'pending'
        safe_path(pending)
        if (not pending.is_dir() or not REQUIRED <= set(names) or len(names) != len(set(names))
                or any(not module_name(name) and name not in DIRECTORIES | {LAUNCHER} for name in names)):
            raise ValueError(f'Повреждён журнал обновления: {transaction}')
        if helper and (transaction / 'python').is_dir() and Path(sys.executable).parent == root / 'python':
            # A running python.exe cannot replace its own directory after a crash.
            python = helper / 'python' / 'python.exe'
            for path in (python.parent, python, helper / 'installer.py'):
                safe_path(path)
            os.execv(python, [str(python), '-I', '-S', '-B', str(helper / 'installer.py'), '--recover'])
        for name in reversed(names):
            target = root / name
            backup = transaction / name
            safe_path(target)
            safe_path(backup)
            if name in DIRECTORIES:
                # Both moves are restartable, including a failure between them.
                if backup.is_dir():
                    if target.exists():
                        target.rename(pending / name)
                    backup.rename(target)
                continue
            if (pending / name).exists():
                continue  # This replacement never took place.
            if backup.exists():
                restored = transaction / 'restore.tmp'
                safe_path(restored)
                shutil.copyfile(backup, restored)
                os.replace(restored, target)
            else:
                target.unlink(missing_ok=True)
        ready.unlink()
    if helper:
        # If our interpreter is still in use, the next normal launch cleans it up.
        if Path(sys.executable).parent == helper / 'python':
            return changed
        if helper.exists():
            try:
                shutil.rmtree(helper)
            except PermissionError:
                return changed
    shutil.rmtree(transaction)
    return changed


def install_patch(root, payload, *, trial=None, components=False, progress=None):
    transaction = root / TRANSACTION
    recover_patch(root)
    transaction.mkdir()
    installed = False
    try:
        names = sorted(file.name for file in payload.iterdir())
        extra = DIRECTORIES | {LAUNCHER} if components else set()
        if not REQUIRED <= set(names) or any(not module_name(name) and name not in extra for name in names):
            raise ValueError('Некорректный состав подготовленного обновления.')
        if trial:
            (transaction / 'token').write_text(trial, encoding='ascii')
            if 'python' in names:
                (transaction / 'helper').write_text(payload.parent.name, encoding='ascii')
        for name in names:
            target = root / name
            safe_path(target)
            safe_path(payload / name)
            if name in DIRECTORIES:
                if not target.is_dir() or not (payload / name).is_dir():
                    raise ValueError(f'Не найдена папка компонента {name}.')
            elif target.exists():
                shutil.copyfile(target, transaction / name)
        pending = transaction / 'pending'
        payload.rename(pending)
        journal = transaction / 'journal.tmp'
        journal.write_text('\n'.join(names), encoding='ascii')
        ready = transaction / 'ready'
        os.replace(journal, ready)
        for index, name in enumerate(names, 1):
            if name in DIRECTORIES:
                (root / name).rename(transaction / name)
            os.replace(pending / name, root / name)
            if progress:
                progress(index * 100 // len(names))
        if not trial:
            ready.unlink()
        installed = True
    finally:
        if not installed or not trial:
            recover_patch(root)


def start_installer(root, stage):
    helper = stage / 'installer.py'
    shutil.copyfile(__file__, helper)
    runtime = stage if (stage / 'python').is_dir() else root
    flags = ['--components'] if (stage / '.components').is_file() else []
    return subprocess.Popen(
        [str(runtime / 'python' / 'python.exe'), '-I', '-S', '-B', str(helper), *flags],
        cwd=root, stdin=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW,
    )


def report_error(message):
    ctypes.windll.user32.MessageBoxW(None, message, 'EZ Capture Translator', 0x10)


class InstallProgress:
    """A small native status window that works without Tk or the target runtime."""
    def __enter__(self):
        user = ctypes.windll.user32
        user.CreateWindowExW.restype = ctypes.c_void_p
        self.window = ctypes.c_void_p(user.CreateWindowExW(
            0x08000080, 'STATIC', 'Подготовка обновления…', 0x90800201,
            (user.GetSystemMetrics(0) - 320) // 2, (user.GetSystemMetrics(1) - 70) // 2,
            320, 70, None, None, None, None))
        return self

    def __call__(self, value):
        if self.window:
            user = ctypes.windll.user32
            user.SetWindowTextW(self.window, f'Установка EZ Capture Translator · {value}%')
            user.UpdateWindow(self.window)

    def __exit__(self, *exc):
        if self.window:
            ctypes.windll.user32.DestroyWindow(self.window)


def launch_trial(root, token, timeout=45):
    ready = root / TRANSACTION / 'ready'
    subprocess.Popen([str(root / LAUNCHER)], cwd=root, env={**os.environ, STARTUP_TOKEN: token})
    deadline = monotonic() + timeout
    while ready.exists():
        if monotonic() >= deadline:
            raise RuntimeError('Новая версия не подтвердила запуск. Закрой её окно для восстановления.')
        sleep(0.1)
    if not (root / TRANSACTION / ('confirmed-' + token)).is_file():
        raise RuntimeError('Обновление не подтверждено новой версией.')


def finish_update(root, stage, components):
    # EOF arrives when the old application process closes its end of the pipe.
    sys.stdin.buffer.read()
    try:
        # Legacy apps recover any pending journal immediately, before our first idle callback.
        payload = stage / 'payload'
        supports_trial = b'confirm_startup' in (payload / 'app.pyw').read_bytes()
        if components and not supports_trial:
            raise ValueError('Компоненты требуют подтверждения запуска новой версии.')
        token = secrets.token_hex(16) if supports_trial else None
        with lock_installation(root, timeout=15), InstallProgress() as progress:
            install_patch(root, stage / 'payload', trial=token, components=components, progress=progress)
        if token:
            launch_trial(root, token)
        else:
            subprocess.Popen([str(root / LAUNCHER)], cwd=root)
    except Exception as error:
        try:
            with lock_installation(root, timeout=3):
                recover_patch(root)
        except Exception as failure:
            report_error(f'Не удалось завершить установку.\n{error}\n'
                         f'Восстановление при следующем запуске.\n{failure}')
            return
        report_error(f'Не удалось установить обновление. Сохранена прежняя версия.\n{error}')
        try:
            subprocess.Popen([str(root / LAUNCHER)], cwd=root)
        except OSError as failure:
            report_error(f'Открой программу через {LAUNCHER}.\n{failure}')
    else:
        # The new process holds the installation lock and has retired the journal.
        if not (root / TRANSACTION / 'helper').exists():
            shutil.rmtree(root / TRANSACTION, ignore_errors=True)
    finally:
        if not (stage / 'python').is_dir():
            shutil.rmtree(stage, ignore_errors=True)


if __name__ == '__main__':
    stage = Path(__file__).resolve().parent
    if not re.fullmatch(r'\.ez-update-[a-z0-9_]{8}', stage.name):
        sys.exit('Помощник запускается только из каталога обновления.')
    if '--recover' in sys.argv:
        with lock_installation(stage.parent, timeout=15):
            recover_patch(stage.parent)
        subprocess.Popen([str(stage.parent / LAUNCHER)], cwd=stage.parent)
    else:
        finish_update(stage.parent, stage, '--components' in sys.argv)
