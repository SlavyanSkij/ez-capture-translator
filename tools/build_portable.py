"""Build the portable Windows x64 ZIP from committed sources and a pinned local runtime."""

import argparse
import hashlib
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from tools.build_update import ROOT, build_update, git


RUNTIME = ROOT / 'build' / 'current'
LAUNCHER = 'EZ Capture Translator.exe'
ICON = 'EZ Capture Translator.ico'
# SHA-256 over sorted relative paths and file digests. Review dependency changes before updating.
RUNTIME_HASH = 'f6177e26fa24f528618305461b932c18b9d92336b4482cfdaf2dd47ee770cdaa'
SECRET = re.compile(rb'-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----|github_pat_[A-Za-z0-9_]{40,}|'
                    rb'gh[pousr]_[a-zA-Z0-9]{36}|hf_[a-zA-Z0-9]{30,}|sk-[a-zA-Z0-9_-]{32,}')


def runtime_files():
    files = {}
    for folder in ('python', 'runner'):
        root = RUNTIME / folder
        if not root.is_dir():
            raise ValueError(f'Нет папки {folder}')
        for path in [root, *root.rglob('*')]:
            if path.is_symlink() or path.is_junction():
                raise ValueError(f'Ссылка в комплекте: {path.name}')
            if path.is_dir() or '__pycache__' in path.parts or path.suffix in ('.pyc', '.pyo'):
                continue
            if path.name == 'direct_url.json':
                continue
            name = path.relative_to(RUNTIME).as_posix()
            if (path.name.lower() in ('settings.json', '.env', '.netrc', 'credentials', 'id_rsa')
                    or path.suffix.lower() in ('.gguf', '.db', '.sqlite', '.sqlite3', '.log', '.key')
                    or 'mmproj' in name.lower()):
                raise ValueError(f'Запрещённый файл: {name}')
            files[name] = path
    return files


def fingerprint(files):
    result = hashlib.sha256()
    for name in sorted(files):
        with files[name].open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').digest()
        result.update(name.encode('utf-8') + b'\0' + digest)
    return result.hexdigest()


def write_sha(path):
    with path.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    path.with_suffix('.zip.sha256').write_text(f'{digest}  {path.name}\n', encoding='ascii')


def build_portable(ref, output):
    commit = git('rev-parse', '--verify', '--end-of-options', f'{ref}^{{commit}}').decode().strip()
    runtime = runtime_files()
    if fingerprint(runtime) != RUNTIME_HASH:
        raise ValueError('Изменился комплект Python или runner. Проверь состав и контрольную сумму.')
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output) as temp:
        stage = Path(temp)
        patch = build_update(commit, stage)
        archive = stage / patch.name.replace('code-update.zip', 'windows-x64.zip')
        with ZipFile(patch) as code:
            files = {name: code.read(name) for name in code.namelist()}
        licenses = git('ls-tree', '-r', '-z', '--name-only', commit, 'licenses').decode().strip('\0').split('\0')
        if not all(re.fullmatch(r'licenses/[A-Za-z0-9._-]+\.txt', name) for name in licenses):
            raise ValueError('Проверь файлы лицензий')
        for name in [ICON, 'Notice.txt', *licenses, 'Launcher.cs']:
            files[name] = git('show', f'{commit}:{name}')
        for name, data in files.items():
            if SECRET.search(data):
                raise ValueError(f'Возможный секрет в {name}')
        (stage / ICON).write_bytes(files[ICON])
        (stage / 'Launcher.cs').write_bytes(files.pop('Launcher.cs'))
        compiler = Path(os.environ['WINDIR']) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
        subprocess.run([compiler, '/nologo', '/target:winexe', '/platform:x64', '/optimize+',
                        '/reference:System.Windows.Forms.dll', '/win32icon:' + ICON,
                        '/out:' + LAUNCHER, 'Launcher.cs'], cwd=stage, check=True)
        runtime[LAUNCHER] = stage / LAUNCHER
        with ZipFile(archive, 'x') as package:
            for name in sorted(files.keys() | runtime.keys()):
                entry = ZipInfo(name)
                entry.compress_type = ZIP_DEFLATED
                entry._compresslevel = 1  # Python 3.12 exposes no public per-entry level.
                if name in files:
                    package.writestr(entry, files[name])
                else:
                    with package.open(entry, 'w') as dest, runtime[name].open('rb') as source:
                        while chunk := source.read(1024 * 1024):
                            dest.write(chunk)
        with ZipFile(archive) as package:
            if set(package.namelist()) != files.keys() | runtime.keys() or package.testzip():
                raise ValueError('Состав или CRC архива не совпадает')
        for path in (patch, archive):
            write_sha(path)
        if any((output / path.name).exists() for path in stage.glob('*.zip*')):
            raise FileExistsError('Выбери другую папку для новой сборки')
        for path in list(stage.glob('*.zip*')):
            path.rename(output / path.name)
        return output / archive.name


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('ref')
    parser.add_argument('--output', type=Path, default=ROOT / 'dist')
    args = parser.parse_args()
    print(build_portable(args.ref, args.output))
