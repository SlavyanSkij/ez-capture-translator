from functools import lru_cache
import re
import unicodedata


AUTO = 'auto'
DEFAULT_TARGET = 'ru'
# Index-Translate language inventory, tables 31–32: https://arxiv.org/html/2609.40181v1#A3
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
    'it': ('Итальянский', '意大利语'),
    'nl': ('Нидерландский', '荷兰语'),
    'pl': ('Польский', '波兰语'),
    'ro': ('Румынский', '罗马尼亚语'),
    'sv': ('Шведский', '瑞典语'),
    'tr': ('Турецкий', '土耳其语'),
    'vi': ('Вьетнамский', '越南语'),
    'th': ('Тайский', '泰语'),
    'id': ('Индонезийский', '印尼语'),
    'ms': ('Малайский', '马来语'),
    'fil': ('Филиппинский', '菲律宾语'),
    'uk': ('Украинский', '乌克兰语'),
    'fa': ('Персидский', '波斯语'),
    'cs': ('Чешский', '捷克语'),
    'el': ('Греческий', '希腊语'),
    'da': ('Датский', '丹麦语'),
    'hu': ('Венгерский', '匈牙利语'),
    'fi': ('Финский', '芬兰语'),
    'nb': ('Норвежский (букмол)', '书面挪威语'),
    'sk': ('Словацкий', '斯洛伐克语'),
    'bg': ('Болгарский', '保加利亚语'),
    'bs': ('Боснийский', '波斯尼亚语'),
    'ca': ('Каталанский', '加泰罗尼亚语'),
    'bn': ('Бенгальский', '孟加拉语'),
    'he': ('Иврит', '希伯来语'),
    'lt': ('Литовский', '立陶宛语'),
    'sl': ('Словенский', '斯洛文尼亚语'),
    'et': ('Эстонский', '爱沙尼亚语'),
    'sq': ('Албанский', '阿尔巴尼亚语'),
    'lv': ('Латышский', '拉脱维亚语'),
    'az': ('Азербайджанский', '阿塞拜疆语（拉丁字母）'),
    'hr': ('Хорватский', '克罗地亚语'),
    'ta': ('Тамильский', '泰米尔语'),
    'ne': ('Непальский', '尼泊尔语'),
    'ur': ('Урду (арабское письмо)', '乌尔都语（阿拉伯字母）'),
    'mk': ('Македонский', '马其顿语'),
    'sr': ('Сербский (кириллица)', '塞尔维亚语（西里尔字母）'),
    'mr': ('Маратхи', '马拉地语'),
    'ka': ('Грузинский', '格鲁吉亚语'),
    'ml': ('Малаялам', '马拉雅拉姆语'),
    'kk': ('Казахский', '哈萨克语'),
    'is': ('Исландский', '冰岛语'),
    'gl': ('Галисийский', '加利西亚语'),
    'kn': ('Каннада', '卡纳达语'),
    'ary': ('Арабский (марокканский)', '摩洛哥阿拉伯语'),
    'gu': ('Гуджарати', '古吉拉特语'),
    'be': ('Белорусский', '白俄罗斯语'),
    'af': ('Африкаанс', '南非荷兰语'),
    'hy': ('Армянский', '亚美尼亚语'),
    'mn': ('Монгольский', '蒙古语（西里尔字母）'),
    'km': ('Кхмерский', '高棉语'),
    'eu': ('Баскский', '巴斯克语'),
    'my': ('Бирманский', '缅甸语'),
    'la': ('Латынь', '拉丁语'),
    'uz-Cyrl': ('Узбекский (кириллица)', '乌兹别克语（西里尔字母）'),
    'te': ('Телугу', '泰卢固语'),
    'or': ('Одия', '奥里亚语'),
    'nn': ('Норвежский (нюнорск)', '新挪威语'),
    'uz': ('Узбекский (латиница)', '乌兹别克语（拉丁字母）'),
    'sw': ('Суахили', '斯瓦希里语'),
    'si': ('Сингальский', '僧伽罗语'),
    'ky': ('Киргизский', '吉尔吉斯语'),
    'so': ('Сомалийский', '索马里语'),
    'pa': ('Панджаби', '旁遮普语（古木基文）'),
    'arz': ('Арабский (египетский)', '埃及阿拉伯语'),
    'cy': ('Валлийский', '威尔士语'),
    'nrm': ('Нормандский', '诺曼语'),
    'ps': ('Пушту', '普什图语'),
    'ga': ('Ирландский', '爱尔兰语'),
    'sr-Latn': ('Сербский (латиница)', '塞尔维亚语（拉丁字母）'),
    'ha': ('Хауса', '豪萨语'),
    'ckb': ('Курдский (сорани)', '中库尔德语（索拉尼语）'),
    'mt': ('Мальтийский', '马耳他语'),
    'yue': ('Кантонский', '粤语（繁体）'),
    'tg': ('Таджикский', '塔吉克语'),
    'kmr': ('Курдский (курманджи)', '北库尔德语（拉丁字母）'),
    'bew': ('Бетави', '贝塔维语'),
    'am': ('Амхарский', '阿姆哈拉语'),
    'lo': ('Лаосский', '老挝语'),
    'lb': ('Люксембургский', '卢森堡语'),
    'fy': ('Фризский', '弗里斯兰语'),
    'dv': ('Мальдивский', '迪维希语'),
    'eo': ('Эсперанто', '世界语'),
    'rw': ('Киньяруанда', '卢旺达语'),
    'ars': ('Арабский (недждийский)', '内志阿拉伯语'),
    'fo': ('Фарерский', '法罗语'),
    'mg': ('Малагасийский', '马拉加斯语'),
    'as': ('Ассамский', '阿萨姆语'),
    'sd': ('Синдхи', '信德语（阿拉伯字母）'),
    'xh': ('Коса', '科萨语'),
    'tk': ('Туркменский', '土库曼语'),
    'ht': ('Гаитянский креольский', '海地克里奥尔语'),
    'gd': ('Шотландский гэльский', '苏格兰盖尔语'),
    'ceb': ('Себуанский', '宿务语'),
    'yi': ('Идиш', '意第绪语'),
    'jv': ('Яванский', '爪哇语'),
    'ba': ('Башкирский', '巴什基尔语'),
    'pap': ('Папьяменто', '帕皮阿门托语'),
    'mi': ('Маори', '毛利语'),
    'ug': ('Уйгурский', '维吾尔语'),
    'tt': ('Татарский', '鞑靼语'),
    'bo': ('Тибетский', '藏语'),
    'mww': ('Хмонг (белый)', '白苗语'),
    'hyw': ('Западноармянский', '西亚美尼亚语'),
    'yo': ('Йоруба', '约鲁巴语'),
    'zu': ('Зулу', '祖鲁语'),
    'sdh': ('Курдский (южный)', '南库尔德语'),
    'sm': ('Самоанский', '萨摩亚语'),
    'co': ('Корсиканский', '科西嘉语'),
    'hif': ('Хинди (Фиджи)', '斐济印地语'),
    'su': ('Сунданский', '巽他语'),
    'ny': ('Чичева', '齐切瓦语'),
    'ig': ('Игбо', '伊博语'),
    'haw': ('Гавайский', '夏威夷语'),
    'st': ('Сесото', '南索托语'),
    'lus': ('Мизо', '米佐语'),
    'sn': ('Шона', '绍纳语'),
    'cv': ('Чувашский', '楚瓦什语'),
    'azb': ('Южноазербайджанский', '南阿塞拜疆语（阿拉伯字母）'),
    'rm': ('Романшский', '罗曼什语'),
    'rn': ('Кирунди', '隆迪语'),
    'hi-Latn': ('Хинди (латиница)', '印地语（拉丁字母）'),
    'sah': ('Якутский', '雅库特语'),
    'ti': ('Тигринья', '提格里尼亚语'),
    'ast': ('Астурийский', '阿斯图里亚斯语'),
    'oc': ('Окситанский', '奥克语'),
    'cnh': ('Хакха-чин', '哈卡钦语'),
    'se': ('Северносаамский', '北萨米语'),
    'nds': ('Нижненемецкий', '低地德语'),
    'os': ('Осетинский', '奥塞梯语'),
    'ur-Latn': ('Урду (латиница)', '乌尔都语（拉丁字母）'),
    'gsw': ('Швейцарский немецкий', '瑞士德语'),
    'anp': ('Ангика', '安吉卡语'),
    'apc': ('Арабский (левантийский)', '黎凡特阿拉伯语'),
    'om': ('Оромо', '奥罗莫语'),
    'nap': ('Неаполитанский', '那不勒斯语'),
    'hsb': ('Верхнелужицкий', '上索布语'),
    'hil': ('Хилигайнон', '希利盖农语'),
    'kl': ('Гренландский', '格陵兰语'),
}
LANGUAGES = dict(sorted(LANGUAGES.items(), key=lambda item: item[1][0]))
TRANSLATION_LANGUAGES = {'ru': ('Русский', '俄语'), **LANGUAGES}
SCRIPT_PREFIXES = {'ar': ('ARABIC',), 'hi': ('DEVANAGARI',), 'ko': ('HANGUL',),
                   'ja': ('HIRAGANA', 'KATAKANA'), 'zh': ('CJK',),
                   'latin': ('LATIN',), 'cyrillic': ('CYRILLIC',)}
SCRIPT_PREFIXES.update({
    'el': ('GREEK',), 'he': ('HEBREW',), 'ka': ('GEORGIAN',), 'hy': ('ARMENIAN',),
    'bn': ('BENGALI',), 'ta': ('TAMIL',), 'te': ('TELUGU',), 'kn': ('KANNADA',),
    'ml': ('MALAYALAM',), 'gu': ('GUJARATI',), 'or': ('ORIYA',), 'pa': ('GURMUKHI',),
    'th': ('THAI',), 'lo': ('LAO ',), 'km': ('KHMER',), 'my': ('MYANMAR',),
    'si': ('SINHALA',), 'bo': ('TIBETAN',), 'dv': ('THAANA',),
})
DETECTOR_CODES = {'tl': 'fil', 'no': 'nb', 'zh-cn': 'zh', 'zh-tw': 'zh'}
SHARED_SCRIPTS = {'hi', 'ar', 'bn', 'he', 'hy', 'latin', 'cyrillic'}


def normalize_language(code):
    return code if isinstance(code, str) and code in TRANSLATION_LANGUAGES else AUTO


def normalize_target_language(code):
    return code if isinstance(code, str) and code in TRANSLATION_LANGUAGES else DEFAULT_TARGET


def resolve_direction(source, target, text, detected=None):
    if source == AUTO:
        source = detect_language(text) if detected is None else detected
        if target == 'ru':
            target = AUTO
    return source, resolve_target(target, source, text)


def resolve_target(selected, source, text):
    if selected != AUTO:
        return selected
    if source == 'ru':
        return 'en'
    return 'ru'


@lru_cache(maxsize=2048)
def character_script(character):
    name = unicodedata.name(character, '')
    for code, prefixes in SCRIPT_PREFIXES.items():
        if name.startswith(prefixes):
            return code
    return None


def count_scripts(text):
    counts = dict.fromkeys(SCRIPT_PREFIXES, 0)
    for character in text:
        if character.isascii():
            counts['latin'] += character.isalpha()
        elif character.isalpha():
            code = character_script(character)
            if code:
                counts[code] += 1
    return counts


def detect_language(text):
    from langdetect import DetectorFactory, LangDetectException, detect_langs

    text = re.sub(r'https?://\S+|\S+@\S+', '', text[:4000])
    counts = count_scripts(text)
    # Kana or Hangul alongside Han characters give a stronger signal than Han alone.
    for code in ('ja', 'ko'):
        if counts[code] >= 2 and counts[code] >= counts['latin'] / 2:
            return code
    script = max(counts, key=counts.get)
    if counts[script] < 2:
        return AUTO
    if script not in SHARED_SCRIPTS:
        return script
    if script == 'cyrillic':
        # OCR often substitutes visually identical Latin glyphs inside a word.
        folded = text.casefold().translate(str.maketrans('aceopxy', 'асеорху'))
        words = set(re.findall('[а-яёіїєґў]+', folded))
        if words & {'дякую', 'привіт', 'допомогу', 'будьмо', 'вітаю', 'допомога'}:
            return 'uk'
        if 'ў' in folded or words & {'дзякуй', 'прывітанне', 'калі', 'беларуская', 'тэкст', 'дзякуем', 'гэта'}:
            return 'be'
        if words & {'здравейте', 'здравей', 'добър'} or words == {'благодаря'}:
            return 'bg'
        if re.search('[ђћ]', folded) or 'хвала' in words:
            return 'sr'
        if re.search('[қғұә]', folded):
            return 'kk'
        if re.search('[ЇїЄєҐґ]', text):
            return 'uk'
        if not re.search('[^а-яё]', ''.join(c for c in folded if character_script(c) == 'cyrillic')):
            if words & {'привет', 'спасибо', 'здравствуйте', 'пожалуйста', 'пока', 'хорошо',
                        'помощь', 'сегодня', 'почему', 'меня', 'тебя', 'сейчас', 'нужно', 'нет', 'дела', 'что', 'это', 'тебе'} or words == {'да'}:
                return 'ru'
    if script == 'latin' and text.strip(' !?.').casefold() in {'hi', 'hello', 'yes', 'no', 'thanks', 'ok', 'open', 'save', 'help'}:
        return 'en'
    if script == 'bn' and re.search('[ৰৱ]', text):
        return 'as'
    if script == 'ar' and re.search('[ٹڈڑںھۓے]', text):
        return 'ur'
    if script in ('he', 'hy', 'bn'):
        return script
    if counts[script] < 4:
        return script if script in ('ar', 'hi') else AUTO
    DetectorFactory.seed = 0
    try:
        most_likely = detect_langs(text)[0]
    except LangDetectException:
        return AUTO
    code = DETECTOR_CODES.get(most_likely.lang, most_likely.lang)
    if script == 'latin' and counts['cyrillic'] and code != 'en':
        return AUTO
    if most_likely.prob >= 0.85 and code in TRANSLATION_LANGUAGES:
        if script == 'cyrillic' and code == 'ru' and (
                counts[script] < 6 or re.search('[іІјЈљЉњЊџЏќЌүҮөӨңҢ]', text)):
            return AUTO
        if script == 'latin' and counts['latin'] < 12 and code not in {'en', 'fr', 'es', 'de', 'pt'}:
            return AUTO
        return code
    return AUTO
