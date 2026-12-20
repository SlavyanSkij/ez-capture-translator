import hashlib
import msvcrt
from dataclasses import dataclass
from pathlib import Path
import shutil
from urllib.request import Request, urlopen

from vision import VISION_BYTES, VISION_NAME, VISION_SHA256, SMALL_BYTES, SMALL_NAME, SMALL_SHA256

SMALL_MODEL = '2B_Q4_K_M'
SMALL_URL = ('https://huggingface.co/IndexTeam/Index-Translate-2B-GGUF/resolve/'
             '3a0eca6ce931d88d00614d427ab3ed8ff0743902/')

DEFAULT_MODEL = 'Q6_K'
MODEL_FILENAME = 'index-translate-9b-q6_k.gguf'
UPSTREAM_FILENAME = 'Index-Translate-9B.Q6_K.gguf'
# The revision, byte counts and SHA256SUMS.txt belong to the same official release.
BASE_URL = ('https://huggingface.co/IndexTeam/Index-Translate-9B-GGUF/resolve/'
            '645939fbab839a656f1bc39975a872bc8ad749f8/')
MODEL_URL = BASE_URL + UPSTREAM_FILENAME + '?download=true'
MODEL_BYTES = 7_558_901_184
MODEL_SHA256 = '5e47c636c75de6c5065f8550869a744e049451ac591a001968872d5c8b4b7898'
CHUNK_SIZE = 1024 * 1024


@dataclass(frozen=True)
class ModelFile:
    title: str
    filename: str
    size: int
    sha256: str
    upstream: str = ''
    base: str = BASE_URL

    @property
    def url(self):
        return self.base + (self.upstream or self.filename) + '?download=true'


MODELS = {
    SMALL_MODEL: ModelFile('Компактная · 2B Q4_K_M', 'Index-Translate-2B.Q4_K_M.gguf', 1_312_164_352,
                           '044b313d29342bd3b2c77cbb64023ca0d209bd9b3247763f9d162767ef2d746a', base=SMALL_URL),
    'Q4_K_M': ModelFile('Облегчённая · 9B Q4_K_M', 'Index-Translate-9B.Q4_K_M.gguf', 5_780_090_304,
                        '9cc6758b0007f4cbf42ea3400768cbff91ae74ef8d640e467158348426d33713'),
    'Q5_K_M': ModelFile('Сбалансированная · 9B Q5_K_M', 'Index-Translate-9B.Q5_K_M.gguf', 6_642_544_064,
                        '46910038bdc6a1c95f18d4e87651ce8df408aa7759757bfac5347bbf69f64439'),
    DEFAULT_MODEL: ModelFile('Качественная · 9B Q6_K', MODEL_FILENAME, MODEL_BYTES, MODEL_SHA256, UPSTREAM_FILENAME),
}
VISION_ID = 'vision'
PROJECTOR = ModelFile('Модуль изображений · 9B Q8_0', VISION_NAME, VISION_BYTES, VISION_SHA256)


SMALL_VISION_ID = 'vision2'
SMALL_PROJECTOR = ModelFile('Модуль изображений · 2B Q8_0', SMALL_NAME, SMALL_BYTES, SMALL_SHA256, base=SMALL_URL)


def model_file(model_id):
    if model_id == SMALL_VISION_ID:
        return SMALL_PROJECTOR
    return PROJECTOR if model_id == VISION_ID else MODELS[model_id]


def find_model(folder, model_id=DEFAULT_MODEL):
    spec = model_file(model_id)
    for name in (spec.filename, spec.upstream):
        if not name:
            continue
        path = Path(folder) / name
        if path.is_file():
            return path
    return None


def _checksum(path, cancelled, progress):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        while not cancelled.is_set():
            chunk = stream.read(CHUNK_SIZE)
            if not chunk:
                return digest.hexdigest()
            digest.update(chunk)
            if progress:
                progress(stream.tell())
    return None


def verify_model(folder, model_id, cancelled, progress=None):
    spec = model_file(model_id)
    path = find_model(folder, model_id)
    if path is None or path.stat().st_size != spec.size:
        raise RuntimeError('Файл отсутствует или его размер не совпадает с оригиналом.')
    digest = _checksum(path, cancelled, progress)
    if digest is None:
        return None
    if digest != spec.sha256:
        raise RuntimeError('Контрольная сумма не совпала. Файл повреждён.')
    return path


def download_model(folder, progress, cancelled, *, model_id=DEFAULT_MODEL, url=None, size=None,
                   sha256=None, verify_progress=None):
    spec = model_file(model_id)
    url, size, sha256 = url or spec.url, size or spec.size, sha256 or spec.sha256
    folder = Path(folder)
    target = folder / spec.filename
    partial = target.with_suffix('.gguf.part')
    with target.with_suffix('.download-lock').open('a+b') as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise RuntimeError('Модель уже скачивается в другом окне программы.') from error
        if find_model(folder, model_id):
            return verify_model(folder, model_id, cancelled, verify_progress)
        if cancelled.is_set():
            return None
        if partial.is_symlink() or (partial.exists() and partial.stat().st_nlink != 1):
            raise RuntimeError('Не удалось безопасно продолжить загрузку в файл .part.')
        with partial.open('a+b') as output:
            offset = output.tell()
            if offset > size:
                output.truncate(0)
                offset = 0
            progress(offset)
            if cancelled.is_set():
                return None
            if offset < size:
                if shutil.disk_usage(folder).free < size - offset:
                    raise RuntimeError('Недостаточно места для загрузки. Освободи место на диске и продолжи.')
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
        digest = _checksum(partial, cancelled, verify_progress)
        if digest is None or cancelled.is_set():
            return None
        if digest != sha256:
            partial.unlink()
            raise RuntimeError('Контрольная сумма модели не совпала. Попробуй скачать её заново.')
        # Windows rename fails if another program installed a file in the meantime.
        partial.rename(target)
        return target
