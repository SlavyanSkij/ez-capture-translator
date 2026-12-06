import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import threading
import time
from urllib.error import URLError
from urllib.request import build_opener, ProxyHandler, Request

from PIL import Image, ImageDraw, ImageFont, ImageOps

from languages import (AUTO, DEFAULT_TARGET, TRANSLATION_LANGUAGES, count_scripts,
                       normalize_language, normalize_target_language)

MODEL_FILENAME = 'index-translate-9b-q6_k.gguf'
OCR_MODELS = {'ar': 'arabic', 'hi': 'devanagari', 'ko': 'korean', 'ru': 'eslav'}
OCR_PARAMS = {
    'Global.use_cls': False,
    'Global.log_level': 'error',
    'EngineConfig.onnxruntime.intra_op_num_threads': 4,
    'EngineConfig.onnxruntime.inter_op_num_threads': 1,
}


def load_image(path):
    with Image.open(path) as image:
        return ImageOps.exif_transpose(image).convert('RGB')


class Recognizer:
    def __init__(self):
        from rapidocr import RapidOCR

        self.ocr = RapidOCR(params=OCR_PARAMS)
        self.specialists = {}

    def specialist(self, code):
        from rapidocr import LangRec, ModelType, OCRVersion, RapidOCR

        if code not in self.specialists:
            script = OCR_MODELS[code]
            model_path = Path(self.ocr.cfg.Global.model_root_dir) / f'{script}_PP-OCRv5_rec_mobile.onnx'
            self.specialists[code] = RapidOCR(params={
                **OCR_PARAMS,
                'Rec.ocr_version': OCRVersion.PPOCRV5,
                'Rec.model_type': ModelType.MOBILE,
                # With the explicit Arabic ONNX, keep its logical Unicode output.
                # RapidOCR otherwise reorders it for drawing, which reverses sentences.
                'Rec.lang_type': LangRec.EN if code == 'ar' else LangRec(script),
                'Rec.model_path': str(model_path),
            })
        return self.specialists[code]

    @staticmethod
    def script_score(result, code):
        counts = count_scripts(' '.join(result.txts))
        code = 'cyrillic' if code == 'ru' else code
        native = counts[code]
        if native < 2:
            return 0
        scores = [float(score) for text, score in zip(result.txts, result.scores, strict=True)
                  if count_scripts(text)[code]]
        return sum(scores) / len(result.txts) * native / sum(counts.values())

    def recognize_pixels(self, pixels, code):
        from rapidocr.main import RapidOCRError, TextClsOutput

        if code != AUTO and code not in OCR_MODELS:
            return self.ocr(pixels)
        processed, record = self.ocr.preprocess_img(pixels)
        try:
            crops, detection = self.ocr.detect_and_crop(processed, record)
        except RapidOCRError:
            return None
        if code in OCR_MODELS:
            result = self.specialist(code).recognize_txt(crops)
        else:
            result = self.ocr.recognize_txt(crops)
            counts = count_scripts(' '.join(result.txts))
            if min(result.scores) < 0.94 or sum(counts.values()) < 4:
                baseline = sum(result.scores) / len(result.scores)
                best_score = max(0.65, baseline - 0.06)
                for script in OCR_MODELS:
                    candidate = self.specialist(script).recognize_txt(crops)
                    score = self.script_score(candidate, script)
                    if score > best_score:
                        result, best_score = candidate, score
        return self.ocr.build_final_output(pixels, detection, TextClsOutput(), result, crops, record)

    def warm_up(self):
        sample = Image.new('RGB', (640, 450), 'white')
        ImageDraw.Draw(sample).multiline_text(
            (24, 20), 'Graphics settings\nFrame rate limit\nWindow mode\nShadow quality\nMotion blur\nApply changes',
            fill='black', spacing=30, font=ImageFont.load_default(size=27),
        )
        self(sample)

    def __call__(self, image, source_language='en'):
        import numpy as np

        scale = max(0.5, min(3, 1950 / max(image.size)))
        size = tuple(max(1, round(dimension * scale)) for dimension in image.size)
        image = image.convert('RGB').resize(size, Image.Resampling.BICUBIC)
        pixels = np.ascontiguousarray(np.asarray(image)[:, :, ::-1])
        result = self.recognize_pixels(pixels, normalize_language(source_language))
        if result is None or not result.txts:
            return ''
        if result.boxes is None:
            return '\n'.join(result.txts)
        parts = []
        previous = None
        for line, box in zip(result.txts, result.boxes, strict=True):
            left, top = np.min(box, axis=0)
            _, bottom = np.max(box, axis=0)
            height = bottom - top
            if previous is not None:
                previous_left, previous_bottom, previous_height = previous
                reference = min(height, previous_height)
                gap = top - previous_bottom
                aligned = abs(left - previous_left) < 0.45 * reference
                similar_size = reference >= 0.75 * max(height, previous_height)
                if aligned and similar_size and 0 <= gap < 0.45 * reference:
                    parts.append(' ')
                elif aligned and 0.45 * reference <= gap < 0.9 * reference:
                    parts.append('\n\n')
                else:
                    parts.append('\n')
            parts.append(line)
            previous = left, bottom, height
        return ''.join(parts)


def recognize(image):
    return Recognizer()(image)


def format_prompt(text, source_language='en', target_language=DEFAULT_TARGET):
    text = text.replace('<|im_start|>', '‹|im_start|›').replace('<|im_end|>', '‹|im_end|›')
    language = TRANSLATION_LANGUAGES.get(source_language)
    target = TRANSLATION_LANGUAGES[normalize_target_language(target_language)][1]
    instruction = (f'请将以下{language[1]}文本翻译为{target}' if language else
                   f'请识别以下文本的原语言并翻译为{target}')
    return (instruction + '，直接输出翻译结果，不要进行任何解释。'
            '原样保留标识符、代码、占位符、数字和换行，不补全未完句。'
            '如果原文来自游戏，按上下文理解游戏术语，例如涉及法力值时 cast 表示施放法术。\n\n' + text)


def translation_payload(text, source_language='en', target_language=DEFAULT_TARGET):
    return {
        'messages': [{'role': 'user', 'content': format_prompt(text, source_language, target_language)}],
        'chat_template_kwargs': {'enable_thinking': False},
        'max_tokens': 1600, 'temperature': 0, 'cache_prompt': False, 'stream': False,
    }


class Translator:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.process = None
        self.closed = threading.Event()
        self.lock = threading.Lock()
        self.opener = build_opener(ProxyHandler({}))
        self.key = secrets.token_urlsafe(32)

    def request(self, route, payload=None, timeout=2):
        data = None if payload is None else json.dumps(payload).encode('utf-8')
        request = Request(self.address + route, data, headers={
            'Content-Type': 'application/json', 'Authorization': f'Bearer {self.key}',
        })
        with self.opener.open(request, timeout=timeout) as response:
            return json.load(response)

    def start(self):
        if self.process is not None and self.process.poll() is None:
            return
        runner = self.folder / 'runner'
        model = self.folder / MODEL_FILENAME
        executable = runner / 'llama-server.exe'
        if not executable.is_file() or not model.is_file():
            raise RuntimeError('В папке программы не хватает движка или файла модели.')
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            port = listener.getsockname()[1]
        self.address = f'http://127.0.0.1:{port}'
        env = os.environ.copy()
        cuda = runner / 'cuda_v12'
        env['GGML_BACKEND_PATH'] = str(cuda / 'ggml-cuda.dll')
        env['PATH'] = str(cuda) + os.pathsep + env.get('PATH', '')
        args = [str(executable), '-m', str(model), '--host', '127.0.0.1', '--port', str(port),
                '-c', '4096', '-np', '1', '--api-key', self.key, '--no-webui', '--no-cache-prompt', '--jinja']
        for layers in ('auto', '0'):
            with self.lock:
                if self.closed.is_set():
                    raise RuntimeError('Приложение закрывается.')
                self.process = subprocess.Popen(
                    [*args, '-ngl', layers], env=env, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
            deadline = time.monotonic() + 120
            while not self.closed.is_set() and self.process.poll() is None and time.monotonic() < deadline:
                try:
                    if self.request('/health').get('status') == 'ok':
                        return
                except (URLError, TimeoutError, ConnectionError):
                    self.closed.wait(0.25)
            with self.lock:
                self.stop_process()
        raise RuntimeError('Не удалось запустить модель. Проверь свободную память и попробуй снова.')

    def translate(self, text, source_language='en', target_language=DEFAULT_TARGET):
        if len(text) > 4000:
            raise ValueError('Текста слишком много. Выдели меньшую область или сократи оригинал.')
        self.start()
        reply = self.request('/v1/chat/completions', translation_payload(text, source_language, target_language), timeout=180)
        choice = reply['choices'][0]
        content = choice['message'].get('content') or ''
        result = content.split('</think>', 1)[-1].removeprefix('<think>').strip()
        if not result:
            raise RuntimeError('Модель вернула пустой перевод.')
        return result + ('\n…' if choice.get('finish_reason') == 'length' else '')

    def stop_process(self):
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            self.process.wait(timeout=5)

    def close(self):
        self.closed.set()
        with self.lock:
            self.stop_process()
