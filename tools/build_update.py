"""Build a GitHub code update ZIP from the specified release commit."""

import argparse
import ast
from pathlib import Path
import re
import subprocess
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


ROOT = Path(__file__).resolve().parents[1]


def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT)


def release_version(source):
    notes = ast.parse(source)
    releases = next(node.value for node in notes.body if isinstance(node, ast.Assign)
                    and any(isinstance(target, ast.Name) and target.id == 'RELEASES' for target in node.targets))
    version = ast.literal_eval(releases)[0][0]
    if not re.fullmatch(r'[0-9]{1,6}(?:\.[0-9]{1,6}){1,2}', version):
        raise ValueError('Некорректная версия в release_notes.py.')
    return version


def build_update(ref, output):
    commit = git('rev-parse', '--verify', '--end-of-options', f'{ref}^{{commit}}').decode().strip()
    files = git('ls-tree', '-z', commit).decode().split('\0')
    names = []
    for entry in filter(None, files):
        metadata, name = entry.split('\t', 1)
        if metadata.startswith('100') and (name == 'app.pyw' or re.fullmatch(r'[a-z][a-z0-9_]*\.py', name)):
            names.append(name)
    if not {'app.pyw', 'app_update.py', 'release_notes.py', 'update_check.py'} <= set(names):
        raise ValueError('Этот коммит не поддерживает встроенные обновления.')

    version = release_version(git('show', f'{commit}:release_notes.py'))

    destination = output / f'EZ-Capture-Translator-{version}-code-update.zip'
    output.mkdir(parents=True, exist_ok=True)
    with ZipFile(destination, 'x', compression=ZIP_DEFLATED) as patch:
        for name in sorted(names):
            entry = ZipInfo(name)
            patch.writestr(entry, git('show', f'{commit}:{name}'), compress_type=ZIP_DEFLATED)
    return destination


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('ref', help='Git commit or release tag')
    parser.add_argument('--output', type=Path, default=ROOT / 'dist')
    args = parser.parse_args()
    print(build_update(args.ref, args.output))
