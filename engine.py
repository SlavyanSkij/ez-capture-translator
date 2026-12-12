from collections import Counter
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import threading
import time
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import build_opener, ProxyHandler, Request

from PIL import Image, ImageOps

from languages import (AUTO, DEFAULT_TARGET, TRANSLATION_LANGUAGES, count_scripts,
                       normalize_language, normalize_target_language)
from model_download import find_model
from vision import image_content, verified_projector

OCR_MODELS = {'ar': 'arabic', 'hi': 'devanagari', 'ko': 'korean', 'ru': 'eslav'}
OCR_PARAMS = {
    'Global.use_cls': False,
    'Global.log_level': 'error',
    'EngineConfig.onnxruntime.intra_op_num_threads': 4,
    'EngineConfig.onnxruntime.inter_op_num_threads': 1,
}
HOTKEY = (r'(?:Ctrl|Alt|Shift|Win|Cmd|Enter|Return|Space|Tab|Esc|Escape|Backspace|Delete|'
          r'Insert|Home|End|PgUp|PgDn|Up|Down|Left|Right|LMB|RMB|MMB|F(?:[1-9]|1\d|2[0-4])|[A-Z0-9])')
PROTECTED_ITEMS = re.compile(
    r'\$\{[^{}\r\n]+\}'
    r'|\{(?:[A-Za-z_]\w*|\d+)(?:[.!:\[\]\w-][^{}\r\n]*)?\}'
    r'|(?<!\d)%(?:\d+\$)?[-+#0]*(?:\d+|\*)?(?:\.(?:\d+|\*))?[hlLzjt]*[diouxXeEfFgGcrsaAnp]'
    r'|</?[A-Za-z][A-Za-z0-9:-]*(?:\s+[A-Za-z_:][\w:.\-]*(?:\s*=\s*(?:"[^"\r\n]*"|\'[^\'\r\n]*\'|[^\s<>]+))?)*\s*/?>'
    rf'|\[(?i:{HOTKEY}(?:\s*\+\s*{HOTKEY})*)\]'
    r'|(?:[+-]|(?<![\w+-])(?<!\d[.,]))\d+(?:[.,]\d+)*(?:%|(?![%\w]|[.,]\d))'
)


LIST_MARKER = re.compile(r'(?:[-*+•]|\d+[.)])\s+')
LITERAL = re.compile(r'```[\s\S]*?(?:```|\Z)|`[^`\r\n]+`|https?://[^\s<>`]+|\r?\n', re.I)
BREAK = re.compile(r'[.!?。！？](?:\s+|(?=[^\x00-\x7f]))')


def translation_parts(text):
    """Yield (translate, text) pairs without sending Markdown code or URLs to the model."""
    offset = 0
    for match in LITERAL.finditer(text):
        yield from prose_parts(text[offset:match.start()], offset == 0 or text[offset - 1] == '\n')
        yield False, match.group()
        offset = match.end()
    yield from prose_parts(text[offset:], offset == 0 or text[offset - 1] == '\n')


def prose_parts(text, line_start):
    if line_start:
        marker = LIST_MARKER.match(text.lstrip())
        if marker:
            end = len(text) - len(text.lstrip()) + marker.end()
            yield False, text[:end]
            text = text[end:]
    # Bound input in bytes, since CJK and Cyrillic can take more tokens per character.
    while text:
        window = text[:2000].encode('utf-8')[:2000].decode('utf-8', errors='ignore')
        end = len(window)
        if end < len(text):
            boundary = max((m.end() for m in BREAK.finditer(window)), default=0)
            if boundary < end // 3:
                boundary = max(window.rfind(' '), window.rfind('\t')) + 1
            end = boundary or end
        part, text = text[:end], text[end:]
        core = part.strip()
        if not core:
            yield False, part
            continue
        start = len(part) - len(part.lstrip())
        if start:
            yield False, part[:start]
        yield any(c.isalpha() for c in core), core
        if start + len(core) < len(part):
            yield False, part[start + len(core):]


def load_image(path):
    with Image.open(path) as image:
        return ImageOps.exif_transpose(image).convert('RGB')


def overlapping_ocr_lines(boxes):
    if boxes is None:
        return 0
    bounds = [(box[:, 0].min(), box[:, 1].min(), box[:, 0].max(), box[:, 1].max()) for box in boxes]
    return sum(
        min(right, next_right) - max(left, next_left) > 0.1 * min(bottom - top, next_bottom - next_top)
        and min(bottom, next_bottom) - max(top, next_top) > 0.65 * min(bottom - top, next_bottom - next_top)
        for (left, top, right, bottom), (next_left, next_top, next_right, next_bottom)
        in zip(bounds, bounds[1:])
    )


@dataclass(frozen=True)
class OCRResult:
    text: str
    uncertain: tuple[str, ...] = ()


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
        def read(recognizer):
            try:
                output = recognizer.recognize_txt(crops)
            except RapidOCRError:
                return None
            if (not output or not output.txts or output.scores is None
                    or len(output.scores) != len(output.txts) or not any(output.txts)):
                return None
            return output

        if code in OCR_MODELS:
            result = read(self.specialist(code))
        else:
            result = read(self.ocr)
            # A short UI label is not evidence of a recognition error.
            if result is None or min(result.scores) < 0.94:
                baseline = sum(result.scores) / len(result.scores) if result else 0
                best_score = max(0.65, baseline - 0.06)
                for script in OCR_MODELS:
                    candidate = read(self.specialist(script))
                    if candidate is None:
                        continue
                    score = self.script_score(candidate, script)
                    if score > best_score:
                        result, best_score = candidate, score
        if result is None:
            return None
        return self.ocr.build_final_output(pixels, detection, TextClsOutput(), result, crops, record)

    def __call__(self, image, source_language='en', *, mode='normal'):
        return self.recognize_details(image, source_language, mode=mode).text

    def recognize_details(self, image, source_language='en', *, mode='normal'):
        import numpy as np

        scale = max(0.5, min(3, 1950 / max(image.size)))
        if mode == 'upscale':
            scale = max(scale, min(4.5, 2700 / max(image.size)))
        elif min(image.size) >= 80 and max(image.size) >= 500:
            # Avoid upscaling large UI captures to three times their native size.
            scale = min(scale, 1.5)
        if image.mode != 'RGB':
            image = image.convert('RGB')
        if mode == 'contrast':
            image = ImageOps.autocontrast(image.convert('L')).convert('RGB')
        elif mode == 'invert':
            image = ImageOps.invert(image)
        code = normalize_language(source_language)
        # Reuse the bundled recognizers for languages sharing the same alphabet.
        code = {'uk': 'ru', 'be': 'ru', 'mr': 'hi', 'ne': 'hi', 'fa': 'ar', 'ur': 'ar'}.get(code, code)

        def recognize_at_scale(factor):
            size = tuple(max(1, round(dimension * factor)) for dimension in image.size)
            resized = image if size == image.size else image.resize(size, Image.Resampling.BICUBIC)
            pixels = np.ascontiguousarray(np.asarray(resized)[:, :, ::-1])
            return self.recognize_pixels(pixels, code)

        result = recognize_at_scale(scale)
        if result is None or not result.txts:
            return OCRResult('')
        overlaps = overlapping_ocr_lines(result.boxes)
        if overlaps and scale > 1.15:
            fallback = recognize_at_scale(1)
            if (fallback is not None and fallback.txts and fallback.boxes is not None
                    and overlapping_ocr_lines(fallback.boxes) < overlaps):
                initial_length = sum(len(text) for text in result.txts)
                fallback_length = sum(len(text) for text in fallback.txts)
                if 0.8 * initial_length <= fallback_length <= 1.5 * initial_length:
                    result = fallback
        scores = getattr(result, 'scores', None)
        uncertain = () if scores is None else tuple(text for text, score in zip(result.txts, scores, strict=True)
                                                    if score < 0.85)
        if result.boxes is None:
            return OCRResult('\n'.join(result.txts), uncertain)
        parts = []
        previous = None
        left_to_right = code != 'ar' and (code != AUTO or not count_scripts(' '.join(result.txts))['ar'])
        for line, box in zip(result.txts, result.boxes, strict=True):
            left, top = np.min(box, axis=0)
            right, bottom = np.max(box, axis=0)
            height = bottom - top
            if previous is not None:
                previous_left, previous_top, previous_right, previous_bottom = previous
                previous_height = previous_bottom - previous_top
                reference = min(height, previous_height)
                gap = top - previous_bottom
                aligned = abs(left - previous_left) < 0.45 * reference
                similar_size = reference >= 0.75 * max(height, previous_height)
                vertical_overlap = min(bottom, previous_bottom) - max(top, previous_top)
                word_gap = left - previous_right
                # OCR padding can make adjacent word boxes overlap slightly.
                same_line = (left_to_right and vertical_overlap > 0.65 * reference
                             and left > previous_left and right > previous_right
                             and -0.4 * reference <= word_gap < 0.6 * reference)
                if similar_size and (same_line or (aligned and 0 <= gap < 0.45 * reference)):
                    if not same_line and LIST_MARKER.match(line):
                        parts.append('\n')
                    elif (not same_line and line[:1].islower()
                          and re.search(r'[^\W\d_]{3,}[-\u00ad]$', parts[-1])):
                        parts[-1] = parts[-1][:-1]
                    else:
                        parts.append(' ')
                elif aligned and 0.45 * reference <= gap < 0.9 * reference:
                    parts.append('\n\n')
                else:
                    parts.append('\n')
            parts.append(line)
            previous = left, top, right, bottom
        return OCRResult(''.join(parts), uncertain)


def recognize(image):
    return Recognizer()(image)


def escape_chat_markers(text):
    return text.replace('<|im_start|>', '‹|im_start|›').replace('<|im_end|>', '‹|im_end|›')


def protected_translation_items(source, translation):
    available = Counter(PROTECTED_ITEMS.findall(translation))
    missing = []
    for item in PROTECTED_ITEMS.findall(source):
        if available[item]:
            available[item] -= 1
        else:
            missing.append(item)
    return missing


def format_prompt(text, source_language='en', target_language=DEFAULT_TARGET, *, context='', style=''):
    language = TRANSLATION_LANGUAGES.get(source_language)
    target = TRANSLATION_LANGUAGES[normalize_target_language(target_language)][1]
    instruction = (f'请将以下{language[1]}文本翻译为{target}' if language else
                   f'请识别以下文本的原语言并翻译为{target}')
    instruction += ('，直接输出翻译结果，不要进行任何解释。'
                    '原样保留标识符、代码、占位符、数字和换行，不补全未完句。'
                    '如果原文来自游戏，按上下文理解游戏术语，例如涉及法力值时 cast 表示施放法术。')
    if context:
        instruction += '\n背景信息（仅供翻译参考）：' + escape_chat_markers(context)
    if style:
        instruction += '\n译文风格：' + escape_chat_markers(style)
    return instruction + '\n\n' + escape_chat_markers(text)


def translation_payload(text, source_language='en', target_language=DEFAULT_TARGET, *, context='', style=''):
    return {
        'messages': [{'role': 'user', 'content': format_prompt(text, source_language, target_language,
                                                               context=context, style=style)}],
        'chat_template_kwargs': {'enable_thinking': False},
        'max_tokens': 1600, 'temperature': 0, 'cache_prompt': False, 'stream': False,
    }


class TranslationCancelled(RuntimeError):
    pass


def check_cancelled(cancel_event):
    if cancel_event is not None and cancel_event.is_set():
        raise TranslationCancelled('Перевод отменён.')


def visible_translation(content, *, complete=False):
    content = content.strip()
    if '</think>' in content:
        return content.split('</think>', 1)[1].strip()
    if content.startswith('<think>') or (not complete and '<think>'.startswith(content)):
        return ''
    return content


def read_gpu_layers(pipe, result, ready):
    with pipe:
        for line in pipe:
            match = re.search(rb'offloaded\s+(\d+)/(\d+)\s+layers to GPU', line, re.IGNORECASE)
            if match:
                result.append((int(match[1]), int(match[2])))
                ready.set()


def disconnect_on_cancel(cancel_event, finished, connection_socket):
    while not finished.is_set():
        if cancel_event.wait(0.05):
            try:
                connection_socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            return


class Translator:
    def __init__(self, folder, backend='auto', gpu_layers=None, cpu_threads=None):
        if backend not in ('auto', 'gpu', 'cpu'):
            raise ValueError('Неизвестный режим CPU/GPU.')
        if gpu_layers is not None and (type(gpu_layers) is not int or gpu_layers < 1):
            raise ValueError('Количество слоёв GPU должно быть положительным числом.')
        if cpu_threads is not None and (type(cpu_threads) is not int or cpu_threads < 1):
            raise ValueError('Количество потоков CPU должно быть положительным числом.')
        self.folder = Path(folder)
        self.backend_mode = backend
        self.gpu_layer_limit = gpu_layers
        self.cpu_threads = cpu_threads
        self.backend = None
        self.gpu_layers = None
        self.total_gpu_layers = None
        self.process = None
        self.closed = threading.Event()
        self.lock = threading.Lock()
        self.start_lock = threading.Lock()
        self.vision_loaded = False
        self.opener = build_opener(ProxyHandler({}))
        self.key = secrets.token_urlsafe(32)

    def request(self, route, payload=None, timeout=2):
        data = None if payload is None else json.dumps(payload).encode('utf-8')
        request = Request(self.address + route, data, headers={
            'Content-Type': 'application/json', 'Authorization': f'Bearer {self.key}',
        })
        with self.opener.open(request, timeout=timeout) as response:
            return json.load(response)

    def backend_options(self):
        thread_args = []
        if self.cpu_threads is not None:
            threads = str(self.cpu_threads)
            thread_args = ['-t', threads, '-tb', threads]
        gpu = ['-ngl', str(self.gpu_layer_limit or 'auto'), *thread_args]
        cpu = ['-ngl', '0', '--device', 'none', *thread_args]
        if self.backend_mode == 'cpu':
            return [cpu]
        if self.backend_mode == 'gpu':
            return [gpu]
        return [gpu, cpu]

    def start(self, cancel_event=None):
        with self.start_lock:
            check_cancelled(cancel_event)
            self.start_process(cancel_event)

    def start_process(self, cancel_event, projector=None):
        if self.process is not None and self.process.poll() is None:
            return
        runner = self.folder / 'runner'
        model = find_model(self.folder)
        executable = runner / 'llama-server.exe'
        if not executable.is_file() or model is None:
            raise RuntimeError('В папке программы не хватает движка или файла модели.')
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            port = listener.getsockname()[1]
        self.address = f'http://127.0.0.1:{port}'
        args = [str(executable), '-m', str(model), '--host', '127.0.0.1', '--port', str(port),
                '-c', '4096', '-np', '1', '--api-key', self.key, '--no-webui', '--no-cache-prompt', '--jinja',
                '--log-verbosity', '4']
        if projector:
            args.extend(['--mmproj', str(projector)])
        for options in self.backend_options():
            check_cancelled(cancel_event)
            env = os.environ.copy()
            cpu = options[1] == '0'
            if cpu:
                env.pop('GGML_BACKEND_PATH', None)
            else:
                cuda = runner / 'cuda_v12'
                env['GGML_BACKEND_PATH'] = str(cuda / 'ggml-cuda.dll')
                env['PATH'] = str(cuda) + os.pathsep + env.get('PATH', '')
            with self.lock:
                if self.closed.is_set():
                    raise RuntimeError('Приложение закрывается.')
                process = self.process = subprocess.Popen(
                    [*args, *options], env=env, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
            detected, offloaded = threading.Event(), []
            threading.Thread(target=read_gpu_layers, args=(process.stderr, offloaded, detected), daemon=True).start()
            healthy = False
            try:
                deadline = time.monotonic() + 120
                while not self.closed.is_set() and process.poll() is None and time.monotonic() < deadline:
                    check_cancelled(cancel_event)
                    try:
                        if self.request('/health').get('status') == 'ok':
                            if not cpu:
                                detected.wait(0.25)
                            check_cancelled(cancel_event)
                            layers, total_layers = offloaded[-1] if offloaded else (None, None)
                            if cpu:
                                layers = 0
                            if self.backend_mode == 'gpu' and not layers:
                                break
                            with self.lock:
                                if self.closed.is_set():
                                    break
                                self.gpu_layers = layers
                                self.total_gpu_layers = total_layers
                                self.backend = None if layers is None else ('gpu' if layers else 'cpu')
                                self.vision_loaded = projector is not None
                                healthy = True
                            return
                    except (URLError, TimeoutError, ConnectionError):
                        self.closed.wait(0.25)
            finally:
                if not healthy:
                    with self.lock:
                        self.stop_process()
        check_cancelled(cancel_event)
        if self.backend_mode == 'gpu':
            raise RuntimeError('Не удалось запустить модель на GPU. Проверь видеопамять или выбери режим «Авто».')
        raise RuntimeError('Не удалось запустить модель. Проверь свободную память и попробуй снова.')

    def stream(self, payload, cancel_event):
        address = urlsplit(self.address)
        connection = HTTPConnection(address.hostname, address.port, timeout=180)
        finished = threading.Event()
        try:
            check_cancelled(cancel_event)
            connection.connect()
            if cancel_event is not None:
                threading.Thread(target=disconnect_on_cancel,
                                 args=(cancel_event, finished, connection.sock), daemon=True).start()
            connection.request('POST', '/v1/chat/completions', json.dumps(payload).encode('utf-8'), headers={
                'Content-Type': 'application/json', 'Authorization': f'Bearer {self.key}',
            })
            with connection.getresponse() as response:
                if response.status != 200:
                    raise RuntimeError(f'Движок перевода вернул ошибку HTTP {response.status}.')
                for line in response:
                    check_cancelled(cancel_event)
                    if not line.startswith(b'data:'):
                        continue
                    data = line[5:].strip()
                    if data == b'[DONE]':
                        return
                    yield json.loads(data)
        except (OSError, HTTPException):
            check_cancelled(cancel_event)
            raise
        finally:
            finished.set()
            connection.close()

    def translate(self, text, source_language='en', target_language=DEFAULT_TARGET, *,
                  on_partial=None, on_stats=None, cancel_event=None, context='', style=''):
        if len(text) > 60_000:
            raise ValueError('За один раз можно перевести до 60 000 символов. Раздели текст на части.')
        started = time.monotonic()
        first = last = None
        output = []
        stats = {}

        def partial(value):
            nonlocal first, last
            now = time.monotonic()
            if first is None:
                first = now
            # Avoid queuing a copy of the entire document for every token.
            if on_partial and (len(text) <= 2000 or last is None or now - last >= 0.1):
                last = now
                on_partial(''.join(output) + value)

        for translate, part in translation_parts(text):
            check_cancelled(cancel_event)
            if translate:
                part = self._translate_part(
                    part, source_language, target_language, context=context, style=style,
                    cancel_event=cancel_event, on_partial=partial, on_stats=stats.update)
            output.append(part)
        check_cancelled(cancel_event)
        if on_stats and stats:
            stats.update(seconds=time.monotonic() - started,
                         first_token_seconds=None if first is None else first - started)
            on_stats(stats)
        return ''.join(output)

    def _translate_part(self, text, source_language, target_language, *,
                        on_partial, on_stats, cancel_event, context, style):
        started = time.monotonic()
        self.start(cancel_event)
        payload = translation_payload(text, source_language, target_language, context=context, style=style)
        return self._generate(payload, started, cancel_event, on_partial, on_stats)

    def translate_image(self, image, source_language, target_language, *,
                        on_partial=None, on_stats=None, cancel_event=None, context='', style=''):
        started = time.monotonic()
        if target_language not in TRANSLATION_LANGUAGES:
            raise ValueError('Выбери язык перевода изображения.')
        check_cancelled(cancel_event)
        payload = translation_payload('', source_language, target_language)
        target = TRANSLATION_LANGUAGES[target_language][1]
        source = TRANSLATION_LANGUAGES.get(source_language)
        language = source[1] if source else ''
        prompt = f'请将图片中的{language}文字翻译为{target}，只输出翻译结果。'
        if context:
            prompt += '\n背景信息：' + escape_chat_markers(context)
        if style:
            prompt += '\n译文风格：' + escape_chat_markers(style)
        payload['messages'][0]['content'] = image_content(image, prompt)
        with self.start_lock:
            check_cancelled(cancel_event)
            if not self.vision_loaded or self.process is None or self.process.poll() is not None:
                projector = verified_projector(self.folder, lambda: check_cancelled(cancel_event))
                with self.lock:
                    self.stop_process()
                self.start_process(cancel_event, projector)
        return self._generate(payload, started, cancel_event, on_partial, on_stats)

    def _generate(self, payload, started, cancel_event, on_partial, on_stats):
        payload.update(stream=True, stream_options={'include_usage': True})
        content = partial = ''
        first_token = finish_reason = tokens_per_second = completion_tokens = None
        events = self.stream(payload, cancel_event)
        try:
            for event in events:
                if 'error' in event:
                    raise RuntimeError('Движок перевода прервал генерацию.')
                completion_tokens = (event.get('usage') or {}).get('completion_tokens', completion_tokens)
                tokens_per_second = (event.get('timings') or {}).get('predicted_per_second', tokens_per_second)
                for choice in event.get('choices', []):
                    finish_reason = choice.get('finish_reason') or finish_reason
                    delta = choice.get('delta', {}).get('content')
                    if delta:
                        content += delta
                        visible = visible_translation(content)
                        if visible and visible != partial:
                            partial = visible
                            if first_token is None:
                                first_token = time.monotonic()
                            if on_partial is not None:
                                on_partial(partial)
        finally:
            events.close()
        check_cancelled(cancel_event)
        if finish_reason is None:
            raise RuntimeError('Движок перевода прервал генерацию.')
        result = visible_translation(content, complete=True)
        if not result:
            raise RuntimeError('Модель вернула пустой перевод.')
        if on_stats is not None:
            ended = time.monotonic()
            if tokens_per_second is None and completion_tokens and first_token is not None and ended > first_token:
                tokens_per_second = completion_tokens / (ended - first_token)
            on_stats({'seconds': ended - started,
                      'first_token_seconds': None if first_token is None else first_token - started,
                      'tokens_per_second': tokens_per_second, 'backend': self.backend,
                      'gpu_layers': self.gpu_layers, 'total_gpu_layers': self.total_gpu_layers})
        return result + ('\n…' if finish_reason == 'length' else '')

    def stop_process(self):
        self.vision_loaded = False
        process, self.process = self.process, None
        self.backend = self.gpu_layers = self.total_gpu_layers = None
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    def close(self):
        self.closed.set()
        with self.lock:
            self.stop_process()
