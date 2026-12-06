import hashlib
import msvcrt
from pathlib import Path
from urllib.request import Request, urlopen


MODEL_FILENAME = 'index-translate-9b-q6_k.gguf'
UPSTREAM_FILENAME = 'Index-Translate-9B.Q6_K.gguf'
MODEL_URL = ('https://huggingface.co/IndexTeam/Index-Translate-9B-GGUF/resolve/main/'
             + UPSTREAM_FILENAME + '?download=true')
MODEL_BYTES = 7_558_901_184
MODEL_SHA256 = '5e47c636c75de6c5065f8550869a744e049451ac591a001968872d5c8b4b7898'
CHUNK_SIZE = 1024 * 1024


def find_model(folder):
    for name in (MODEL_FILENAME, UPSTREAM_FILENAME):
        path = folder / name
        if path.is_file():
            return path
    return None


def download_model(folder, progress, cancelled, *, url=MODEL_URL, size=MODEL_BYTES, sha256=MODEL_SHA256):
    folder = Path(folder)
    target = folder / MODEL_FILENAME
    partial = target.with_suffix('.gguf.part')
    with target.with_suffix('.download-lock').open('a+b') as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise RuntimeError('Модель уже скачивается в другом окне программы.') from error
        if existing := find_model(folder):
            return existing
        with partial.open('a+b') as output:
            offset = output.tell()
            if offset > size:
                output.truncate(0)
                offset = 0
            progress(offset)
            if offset < size:
                headers = {'User-Agent': 'EZ Capture Translator'}
                if offset:
                    headers['Range'] = f'bytes={offset}-'
                with urlopen(Request(url, headers=headers), timeout=30) as response:
                    if response.status == 200:
                        output.truncate(0)
                        offset = 0
                    elif (response.status != 206 or not offset
                          or response.headers.get('Content-Range') != f'bytes {offset}-{size - 1}/{size}'):
                        raise RuntimeError('Сервер прислал неожиданный диапазон. Попробуй ещё раз.')
                    while not cancelled.is_set():
                        chunk = response.read(CHUNK_SIZE)
                        if not chunk:
                            break
                        if offset + len(chunk) > size:
                            raise RuntimeError('Сервер прислал файл неожиданного размера.')
                        output.write(chunk)
                        offset += len(chunk)
                        progress(offset)
        if cancelled.is_set():
            return None
        if offset != size:
            raise RuntimeError('Загрузка прервалась. Нажми «Повторить загрузку», чтобы продолжить.')
        with partial.open('rb') as downloaded:
            digest = hashlib.file_digest(downloaded, 'sha256').hexdigest()
        if cancelled.is_set():
            return None
        if digest != sha256:
            partial.unlink()
            raise RuntimeError('Контрольная сумма модели не совпала. Попробуй скачать её заново.')
        partial.replace(target)
        return target
