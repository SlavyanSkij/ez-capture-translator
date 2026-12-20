"""Optional, local Index-Translate image projector."""
import base64
import hashlib
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageOps

VISION_NAME = 'Index-Translate-9B.mmproj-Q8_0.gguf'
VISION_BYTES = 620_690_272
VISION_SHA256 = '0c654bbb219cea5dbb80656ec506e308c82b06aac7287f7636b9b6d06a44b957'


SMALL_NAME = 'Index-Translate-2B.mmproj-Q8_0.gguf'
SMALL_BYTES = 361_518_144
SMALL_SHA256 = 'b100ca29aaf437461d0b22ada7492d5d2dfeaa15959e329c4267598ddebe446d'


def vision_available(folder, small=False):
    path = Path(folder) / (SMALL_NAME if small else VISION_NAME)
    try:
        return path.is_file() and path.stat().st_size == (SMALL_BYTES if small else VISION_BYTES)
    except OSError:
        return False


def verified_projector(folder, check, small=False):
    path = Path(folder) / (SMALL_NAME if small else VISION_NAME)
    if not vision_available(folder, small):
        raise RuntimeError(f'В папке программы нужен модуль {path.name}.')
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        while chunk := stream.read(1024 * 1024):
            check()
            digest.update(chunk)
    if digest.hexdigest() != (SMALL_SHA256 if small else VISION_SHA256):
        raise RuntimeError('Контрольная сумма модуля изображений не совпадает. Скачай его заново.')
    return path


def image_content(image, prompt):
    # Bound visual tokens and avoid sending the original file or embedded metadata.
    image = ImageOps.contain(image, (1280, 1280), Image.Resampling.LANCZOS) if max(image.size) > 1280 else image
    rgb = image.convert('RGB')
    rgb.info.clear()
    buffer = BytesIO()
    rgb.save(buffer, 'PNG', compress_level=1)
    data = base64.b64encode(buffer.getvalue()).decode('ascii')
    return [{'type': 'text', 'text': prompt},
            {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,' + data}}]
