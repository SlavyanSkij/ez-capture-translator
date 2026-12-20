from collections import Counter
import ctypes
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException
from functools import lru_cache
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

from PIL import Image, ImageChops, ImageOps

from languages import (AUTO, DEFAULT_TARGET, TRANSLATION_LANGUAGES, count_scripts,
                       normalize_language, normalize_target_language)
from model_download import DEFAULT_MODEL, SMALL_MODEL, find_model
from vision import image_content, verified_projector

OCR_MODELS = {'ar': 'arabic', 'hi': 'devanagari', 'ko': 'korean', 'ru': 'eslav'}
OCR_PARAMS = {
    # Captures are already scaled in recognize_details. RapidOCR's 736 px
    # minimum otherwise expands a single subtitle into a multi-megapixel image.
    'Det.limit_side_len': 256,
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


def prose_parts(text, line_start, *, protect=False):
    if line_start:
        marker = LIST_MARKER.match(text.lstrip())
        if marker:
            end = len(text) - len(text.lstrip()) + marker.end()
            yield False, text[:end]
            text = text[end:]
    # Keep whole protected tokens at document chunk boundaries, even in a long URL.
    spans = INLINE.finditer(text) if protect and len(text) > 500 else iter(())
    span = next(spans, None)
    offset = 0
    # Bound input in bytes, since CJK and Cyrillic can take more tokens per character.
    while text:
        window = text[:2000].encode('utf-8')[:2000].decode('utf-8', errors='ignore')
        end = len(window)
        if end < len(text):
            boundary = window.rfind('\n') + 1
            if boundary < end // 3:
                boundary = max((m.end() for m in BREAK.finditer(window)), default=0)
            if boundary < end // 3:
                boundary = max(window.rfind(' '), window.rfind('\t')) + 1
            end = boundary or end
            while span and span.end() <= offset + end:
                span = next(spans, None)
            if span and span.start() < offset + end:
                end = span.start() - offset
                if not end:
                    yield False, span.group()
                    text = text[span.end() - offset:]
                    offset = span.end()
                    span = next(spans, None)
                    continue
        offset += end
        part, text = text[:end], text[end:]
        core = part.strip()
        if not core:
            yield False, part
            continue
        start = len(part) - len(part.lstrip())
        if start:
            yield False, part[:start]
        yield any(c.isalpha() for c in core) and not (protect and INLINE.fullmatch(core)), core
        if start + len(core) < len(part):
            yield False, part[start + len(core):]


BLOCK = re.compile(r'\x60{3}[\s\S]*?(?:\x60{3}|\Z)|(?:\r?\n[ \t]*){2,}')
INLINE = re.compile(
    r'\x60[^\x60\r\n]+\x60|(?i:https?)://[^\s<>\x60]+|%[A-Za-z_]\w*%|\$\{[^{}\r\n]+\}'
    r'|\$[A-Za-z_]\w*|\{\{[^{}\r\n]+\}\}|' + PROTECTED_ITEMS.pattern
)


def document_parts(text):
    """Keep adjacent lines together, with exact layout and code on the outside."""
    offset = 0
    for hit in BLOCK.finditer(text):
        yield from document_prose(text[offset:hit.start()])
        yield False, hit.group()
        offset = hit.end()
    yield from document_prose(text[offset:])


def document_prose(text):
    yield from prose_parts(text, '\n' not in text, protect=True)


def literal_parts(text):
    offset = 0
    for hit in INLINE.finditer(text):
        yield from translation_parts(text[offset:hit.start()])
        yield False, hit.group()
        offset = hit.end()
    yield from translation_parts(text[offset:])


BRACED_NAME = re.compile(r'(?<![\x60\{$])\{[^\W\d]\w*\}(?![\x60\}])')


def restore_name(source, result):
    """Repair a single translated variable only when correspondence is unambiguous."""
    if '{' not in source:
        return result
    expected = BRACED_NAME.findall(source)
    found = BRACED_NAME.findall(result)
    if len(expected) == len(found) == 1 and expected != found:
        return result.replace(found[0], expected[0], 1)
    return result


def inline_items(line):
    return Counter(item.rstrip('.,!?;:。') if item.lower().startswith(('http://', 'https://')) else item
                   for item in INLINE.findall(line))


def intact(source, result):
    lines = result.splitlines()
    if len(lines) != len(source.splitlines()):
        return False
    for before, after in zip(source.splitlines(), lines):
        if before.strip() and not after.strip():
            return False
        marker = LIST_MARKER.match(before.lstrip())
        if marker and not after.lstrip().startswith(marker.group()):
            return False
        if inline_items(before) != inline_items(after):
            return False
    return True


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


def focus_text(image):
    """Only trim genuinely uniform margins, never guess which subtitle to keep."""
    if image.width * image.height < 16_000:
        return image
    corner = image.getpixel((0, 0))
    if any(image.getpixel(point) != corner for point in
           ((image.width - 1, 0), (0, image.height - 1), (image.width - 1, image.height - 1))):
        return image
    box = ImageChops.difference(image, Image.new('RGB', image.size, corner)).getbbox()
    if not box:
        return image
    x, y, right, bottom = box
    if (right - x) * (bottom - y) > image.width * image.height // 3:
        return image
    return ImageOps.expand(image.crop(box), border=28, fill=corner)


def reading_order(boxes, rtl=False):
    """Split only at wide empty gutters spanning two or more rows on each side."""
    if len(boxes) < 4:
        return range(len(boxes))
    import numpy as np
    lows, highs = np.min(boxes, axis=1), np.max(boxes, axis=1)
    height = max(1, np.median(highs[:, 1] - lows[:, 1]))
    order = np.argsort(lows[:, 0])
    gaps = lows[order[1:], 0].astype(float) - np.maximum.accumulate(highs[order[:-1], 0])
    cut = int(gaps.argmax()) + 1
    if gaps[cut - 1] < 2 * height or min(cut, len(order) - cut) < 2:
        return range(len(boxes))
    left = set(order[:cut])
    a, b = sorted(left), sorted(set(order) - left)
    if any(np.ptp(lows[col, 1]) < height for col in (a, b)):
        return range(len(boxes))
    if min(highs[a, 1].max(), highs[b, 1].max()) <= max(lows[a, 1].min(), lows[b, 1].min()):
        return range(len(boxes))
    return b + a if rtl else a + b


class Recognizer:
    def __init__(self, threads=4):
        from rapidocr import RapidOCR

        self.params = {**OCR_PARAMS, 'EngineConfig.onnxruntime.intra_op_num_threads': threads}
        self.ocr = RapidOCR(params=self.params)
        self.specialists = {}

    def specialist(self, code):
        from rapidocr import LangRec, ModelType, OCRVersion, RapidOCR

        if code not in self.specialists:
            script = OCR_MODELS[code]
            model_path = Path(self.ocr.cfg.Global.model_root_dir) / f'{script}_PP-OCRv5_rec_mobile.onnx'
            self.specialists[code] = RapidOCR(params={
                **self.params,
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

        if image.mode != 'RGB':
            image = image.convert('RGB')
        image = focus_text(image)
        scale = max(0.5, min(3, 1950 / max(image.size)))
        if mode == 'upscale':
            scale = max(scale, min(4.5, 2700 / max(image.size)))
        elif min(image.size) >= 80 and max(image.size) >= 500:
            # Avoid upscaling large UI captures to three times their native size.
            scale = min(scale, 1.5)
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
        if mode == 'normal' and (result is None or not result.txts):
            low, high = image.convert('L').getextrema()
            if 0 < high - low < 64:
                image = ImageOps.autocontrast(image.convert('L')).convert('RGB')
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
        for index in reading_order(result.boxes, not left_to_right):
            line, box = result.txts[index], result.boxes[index]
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


GAME_RESERVE_MIB = 6144


def available_vram():
    """Query the NVIDIA driver once per gaming startup. Leave multi-GPU placement to llama.cpp."""
    try:
        nvml = ctypes.WinDLL('nvml.dll', winmode=0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32
        if nvml.nvmlInit_v2():
            return None
        try:
            count = ctypes.c_uint()
            if nvml.nvmlDeviceGetCount_v2(ctypes.byref(count)) or count.value != 1:
                return None
            device = ctypes.c_void_p()
            if nvml.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(device)):
                return None
            memory = (ctypes.c_ulonglong * 3)()  # total, free, used (bytes)
            if not nvml.nvmlDeviceGetMemoryInfo(device, memory):
                return memory[1] // 1048576
        finally:
            nvml.nvmlShutdown()
    except (AttributeError, OSError):
        return None


@lru_cache(maxsize=4)
def runtime_options(executable, gaming=False):
    # Older portable installations may have a different llama.cpp build.
    try:
        help_text = subprocess.check_output(
            [str(executable), '--help'], stderr=subprocess.STDOUT, timeout=5,
            creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return []
    flags = [('--cache-ram', '0'), ('--threads-http', '2'), ('--no-warmup',),
             ('--poll', '0'), ('--poll-batch', '0'), ('--load-mode', 'none')]
    if gaming:
        flags.extend([('--prio', '-1'), ('--fit-target', str(GAME_RESERVE_MIB))])
    return [arg for flag in flags if flag[0].encode() in help_text for arg in flag]


class Translator:
    def __init__(self, folder, backend='auto', gpu_layers=None, cpu_threads=None, *, gaming=False, model_id=DEFAULT_MODEL):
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
        self.gaming = gaming
        self.model_id = model_id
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
        if self.gaming:
            free = available_vram()
            if free is not None and free <= GAME_RESERVE_MIB:
                return [cpu]
        return [gpu, cpu]

    def start(self, cancel_event=None):
        with self.start_lock:
            check_cancelled(cancel_event)
            self.start_process(cancel_event)

    def start_process(self, cancel_event, projector=None):
        if self.process is not None and self.process.poll() is None:
            return
        runner = self.folder / 'runner'
        model = find_model(self.folder, self.model_id)
        executable = runner / 'llama-server.exe'
        if not executable.is_file() or model is None:
            raise RuntimeError('В папке программы не хватает движка или файла модели.')
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            port = listener.getsockname()[1]
        self.address = f'http://127.0.0.1:{port}'
        args = [str(executable), '-m', str(model), '--host', '127.0.0.1', '--port', str(port),
                '-c', '4096', '-np', '1', '--api-key', self.key, '--no-webui', '--no-cache-prompt', '--jinja',
                '--log-verbosity', '4', *runtime_options(executable, self.gaming)]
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
                        self.closed.wait(0.08)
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

        previous = ''
        def emit(translate, part, grouped=True):
            nonlocal previous
            check_cancelled(cancel_event)
            if not translate:
                if '\n\n' in part.replace('\r', '') or part.startswith('\x60\x60\x60'):
                    previous = ''
                output.append(part)
                return
            hints = context.encode()[:900].decode(errors='ignore') if grouped else ''
            if previous and grouped:
                hints += ' 前文（只供参考，不要翻译）：' + json.dumps(previous, ensure_ascii=False)
            value = self._translate_part(
                part, source_language, target_language, context=hints, style=style,
                cancel_event=cancel_event, on_partial=partial, on_stats=stats.update)
            value = restore_name(part, value)
            if hints and not intact(part, value) and not value.endswith('\n…'):
                # Some models echo reference text. Keep the source separate on retry.
                value = self._translate_part(
                    part, source_language, target_language, context='', style=style,
                    cancel_event=cancel_event, on_partial=partial, on_stats=stats.update)
                value = restore_name(part, value)
            clipped = value.endswith('\n…')
            if (grouped or INLINE.search(part)) and (clipped or not intact(part, value)):
                if grouped and '\n' in part:
                    # Preserve the marker with its punctuation and give each line one
                    # complete attempt before separating inline tokens.
                    for row in re.split(r'(\r?\n)', part):
                        if row in ('\r\n', '\n'):
                            output.append(row)
                        else:
                            for flag, piece in prose_parts(row, True, protect=True):
                                emit(flag, piece, False)
                    return
                pieces = list(literal_parts(part))
                if len(pieces) > 1:
                    for flag, piece in pieces:
                        emit(flag, piece, False)
                    return
            if clipped and len(part) > 80:
                mid = len(part) // 2
                cut = part.rfind(' ', mid // 2, mid + 1)
                cut = cut if cut > 0 else mid
                for piece in (part[:cut], part[cut:]):
                    for flag, chunk in document_prose(piece):
                        emit(flag, chunk)
                return
            if '\n' in part and intact(part, value):
                # Restore CRLF, indentation and tabs on each original line.
                chunks = iter(value.splitlines())
                value = re.sub(r'[^\r\n]+', lambda m: re.match(r'[ \t]*', m[0])[0]
                               + next(chunks).strip() + re.search(r'[ \t]*$', m[0])[0], part)
            output.append(value)
            previous = (previous + ' ' + part).encode()[-384:].decode(errors='ignore')

        for translate, part in document_parts(text):
            emit(translate, part)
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
        payload['messages'][0]['content'] = image_content(focus_text(image.convert('RGB') if image.mode != 'RGB' else image), prompt)
        self.start_vision(cancel_event)
        return self._generate(payload, started, cancel_event, on_partial, on_stats)

    def start_vision(self, cancel_event=None):
        with self.start_lock:
            check_cancelled(cancel_event)
            if not self.vision_loaded or self.process is None or self.process.poll() is not None:
                projector = verified_projector(self.folder, lambda: check_cancelled(cancel_event),
                                               self.model_id == SMALL_MODEL)
                with self.lock:
                    self.stop_process()
                self.start_process(cancel_event, projector)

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
