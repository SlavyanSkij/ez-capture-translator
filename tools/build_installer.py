"""Build the one-click Windows installer from the verified portable ZIP."""

import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZipFile

if __package__:
    from .build_update import release_version
else:
    from build_update import release_version


ROOT = Path(__file__).resolve().parents[1]
ICON = 'EZ Capture Translator.ico'


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def build_installer(archive, output, test_directory=None):
    if output.suffix.lower() != '.exe' or output.exists():
        raise ValueError('Укажи новый файл .exe')
    checksum = digest(archive)
    if archive.with_suffix('.zip.sha256').read_text('ascii').split()[0] != checksum:
        raise ValueError('SHA-256 архива не совпадает')
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temp:
        stage = Path(temp).resolve()
        with ZipFile(archive) as package:
            for name in ['EZ Capture Translator.exe', 'app.pyw', 'python/pythonw.exe']:
                package.getinfo(name)
            (stage / ICON).write_bytes(package.read(ICON))
            version = release_version(package.read('release_notes.py'))
        (stage / 'Payload.cs').write_text(
            'static class Payload {'
            f'public const string Version = "{version}";'
            f'public const long Size = {archive.stat().st_size}L;'
            f'public const string Hash = "{checksum}";'
            '}', encoding='ascii')
        compiler = Path(os.environ['WINDIR']) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
        mode = ['/target:winexe'] if test_directory is None else ['/target:exe', '/define:TEST']
        subprocess.run([compiler, '/nologo', *mode, '/platform:x64', '/optimize+', '/codepage:65001',
                        '/reference:System.IO.Compression.dll', '/reference:System.Windows.Forms.dll',
                        '/reference:System.Drawing.dll', '/reference:Microsoft.CSharp.dll',
                        '/win32icon:' + ICON, '/out:Setup.exe', ROOT / 'Installer.cs', 'Payload.cs'],
                       cwd=stage, check=True)
        setup = stage / 'Setup.exe'
        with setup.open('ab') as target, archive.open('rb') as source:
            shutil.copyfileobj(source, target, 1024 * 1024)
        if test_directory is not None:
            subprocess.run([setup, test_directory.resolve()], check=True)
            return
        setup.rename(output)
    output.with_suffix('.exe.sha256').write_text(f'{digest(output)}  {output.name}\n', encoding='ascii')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--test-directory', type=Path,
                        help='Only test extraction here without creating shortcuts or launching the app')
    args = parser.parse_args()
    build_installer(args.archive, args.output, args.test_directory)
