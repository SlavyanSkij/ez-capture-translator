import re
import unicodedata


AUTO = 'auto'
DEFAULT_TARGET = 'ru'
LANGUAGES = {
    'en': ('Английский', '英文'),
    'zh': ('Китайский (упрощённый)', '简体中文'),
    'es': ('Испанский', '西班牙语'),
    'fr': ('Французский', '法语'),
    'de': ('Немецкий', '德语'),
    'pt': ('Португальский', '葡萄牙语'),
    'hi': ('Хинди', '印地语'),
    'ar': ('Арабский', '阿拉伯语'),
    'ja': ('Японский', '日语'),
    'ko': ('Корейский', '韩语'),
}
TRANSLATION_LANGUAGES = {'ru': ('Русский', '俄语'), **LANGUAGES}
SCRIPT_PREFIXES = {'ar': ('ARABIC',), 'hi': ('DEVANAGARI',), 'ko': ('HANGUL',),
                   'ja': ('HIRAGANA', 'KATAKANA'), 'zh': ('CJK',),
                   'latin': ('LATIN',), 'cyrillic': ('CYRILLIC',)}
SCRIPT_PRIORITY = ('ar', 'hi', 'ko', 'ja', 'zh')


def normalize_language(code):
    return code if isinstance(code, str) and code in TRANSLATION_LANGUAGES else AUTO


def normalize_target_language(code):
    return code if isinstance(code, str) and code in TRANSLATION_LANGUAGES else DEFAULT_TARGET


def resolve_target(selected, source, text):
    if selected != AUTO:
        return selected
    if source == 'ru':
        return 'en'
    if source == AUTO:
        counts = count_scripts(text)
        if counts['cyrillic'] > counts['latin']:
            return 'en'
    return 'ru'


def count_scripts(text):
    counts = dict.fromkeys(SCRIPT_PREFIXES, 0)
    for character in text:
        if character.isalpha():
            name = unicodedata.name(character, '')
            for code, prefixes in SCRIPT_PREFIXES.items():
                if name.startswith(prefixes):
                    counts[code] += 1
                    break
    return counts


def detect_language(text):
    from langdetect import DetectorFactory, LangDetectException, detect_langs

    text = re.sub(r'https?://\S+|\S+@\S+', '', text[:4000])
    counts = count_scripts(text)
    for code in SCRIPT_PRIORITY:
        if counts[code] >= 2 and counts[code] >= counts['latin'] / 2:
            return code
    if counts['latin'] + counts['cyrillic'] < 4:
        return AUTO
    DetectorFactory.seed = 0
    try:
        most_likely = detect_langs(text)[0]
    except LangDetectException:
        return AUTO
    if most_likely.prob >= 0.85 and most_likely.lang in TRANSLATION_LANGUAGES:
        return most_likely.lang
    return AUTO
