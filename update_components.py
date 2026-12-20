"""Signed, base-specific updates for the Windows x64 distribution."""

import ctypes
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
from zipfile import ZipFile

from app_update import LAUNCHER, safe_path
from update_check import MAX_PATCH_BYTES, RELEASES_URL, UpdatePackage, version_key


LIMITS = {'code': MAX_PATCH_BYTES, 'launcher': 16 << 20, 'runner': 2 << 30, 'python': 2 << 30}
REQUIRED_FILES = {'launcher': LAUNCHER, 'runner': 'runner/llama-server.exe', 'python': 'python/pythonw.exe'}


@dataclass(frozen=True)
class Component:
    name: str
    url: str
    size: int
    sha256: str


class PssPadding(ctypes.Structure):
    _fields_ = [('algorithm', ctypes.c_wchar_p), ('salt_bytes', ctypes.c_ulong)]


def verify_signature(data, signature, key_blob):
    """Verify the exact manifest bytes with Windows CNG, RSA-PSS/SHA-256."""
    if not key_blob or len(signature) < 256:
        raise ValueError('Нет доверенного ключа или подписи обновления.')
    cng = ctypes.WinDLL('bcrypt.dll')
    provider, key = ctypes.c_void_p(), ctypes.c_void_p()
    if cng.BCryptOpenAlgorithmProvider(ctypes.byref(provider), 'RSA', None, 0):
        raise ValueError('Windows не открыла службу проверки подписи.')
    try:
        if cng.BCryptImportKeyPair(provider, None, 'RSAPUBLICBLOB', ctypes.byref(key),
                                   key_blob, len(key_blob), 0):
            raise ValueError('Неверный открытый ключ обновлений.')
        padding = PssPadding('SHA256', 32)
        digest = sha256(data).digest()
        if cng.BCryptVerifySignature(key, ctypes.byref(padding), digest, len(digest),
                                     signature, len(signature), 8):  # BCRYPT_PAD_PSS
            raise ValueError('Подпись обновления не прошла проверку.')
    finally:
        if key.value:
            cng.BCryptDestroyKey(key)
        cng.BCryptCloseAlgorithmProvider(provider, 0)


def signed_package(data, signature, key, installed, version):
    verify_signature(data, signature, key)
    manifest = json.loads(data)
    if (not isinstance(manifest, dict) or type(manifest.get('schema')) is not int
            or manifest['schema'] != 1 or manifest.get('platform') != 'windows-x64'
            or manifest.get('base') != installed or manifest.get('version') != version
            or not version_key(installed) or not version_key(version)
            or version_key(installed) >= version_key(version)):
        raise ValueError('Обновление не подходит для установленной версии.')
    # Each manifest contains only the components that change from this exact base.
    # Asset names are derived locally, never taken from the network.
    components = manifest.get('components')
    if not isinstance(components, dict) or 'code' not in components or not components.keys() <= LIMITS.keys():
        raise ValueError('Неверный состав обновления.')
    files = {}
    for name, info in components.items():
        if (not isinstance(info, dict) or type(info.get('size')) is not int
                or not 0 < info['size'] <= LIMITS[name] or not isinstance(info.get('sha256'), str)
                or not re.fullmatch('[a-f0-9]{64}', info['sha256'])):
            raise ValueError('Неверные данные компонента.')
        # A legacy client must never install the code portion of a runtime upgrade on its own.
        filename = f'EZ-Capture-Translator-{version}-{name}.zip'
        url = f'{RELEASES_URL}/download/v{version}/{filename}'
        files[name] = Component(name, url, info['size'], info['sha256'])
    code = files.pop('code')
    return UpdatePackage(code.url, code.size, code.sha256, tuple(files.values()), signed=True, base=installed)


def unpack_component(archive, payload, component, cancelled):
    """Extract files only into a fresh component subtree, never into the installation."""
    required = REQUIRED_FILES[component]
    with ZipFile(archive) as package:
        entries = package.infolist()
        names = {entry.filename.casefold() for entry in entries}
        if (len(entries) > 25000 or len(names) != len(entries) or required not in package.namelist()
                or (component == 'python' and 'python/python.exe' not in package.namelist())
                or sum(entry.file_size for entry in entries) > 2 * LIMITS[component]):
            raise ValueError('Неверный состав или размер компонента.')
        for entry in entries:
            name = entry.filename
            parts = name.split('/')
            if (entry.orig_filename != name or stat.S_IFMT(entry.external_attr >> 16) not in (0, stat.S_IFREG)
                    or (name != required if component == 'launcher' else parts[0] != component or len(parts) < 2)
                    or any(not part or part.endswith((' ', '.')) or PureWindowsPath(part).is_reserved()
                           or re.search(r'[<>:"\\|?*\x00-\x1f]', part) for part in parts)):
                raise ValueError('Недопустимый путь в компоненте обновления.')
            target = payload.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with package.open(entry) as source, target.open('xb') as output:
                while block := source.read(1024 * 1024):
                    if cancelled.is_set():
                        return
                    output.write(block)


def copy_recovery_python(root, stage):
    """A running interpreter locks its DLLs. Use an isolated copy without third-party packages."""
    source, target = root / 'python', stage / 'python'
    safe_path(source)
    target.mkdir()
    for file in source.iterdir():
        if file.suffix.lower() in ('.dll', '.zip') or file.name == 'python.exe':
            safe_path(file)
            shutil.copyfile(file, target / file.name)

    def exclude(path, names):
        skipped = {'site-packages', '__pycache__'}
        for name in set(names) - skipped:
            safe_path(Path(path) / name)
        return skipped

    for folder in ('DLLs', 'Lib'):
        safe_path(source / folder)
        shutil.copytree(source / folder, target / folder, ignore=exclude)
    (stage / 'Recover.cmd').write_text(
        '@echo off\n"%~dp0python\\python.exe" -I -S -B "%~dp0installer.py" --recover\n'
        'if errorlevel 1 pause\n', encoding='ascii')
