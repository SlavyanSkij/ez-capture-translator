from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from languages import normalize_language


ALT, CTRL, SHIFT = 1, 2, 4
KEY_NAMES = {
    **{key: chr(key) for key in (*range(48, 58), *range(65, 91))},
    **{key: f'F{key - 111}' for key in range(112, 136)},
    32: 'Space',
}


@dataclass(frozen=True)
class Hotkey:
    modifiers: int
    key: int

    def __post_init__(self):
        if (type(self.modifiers) is not int or not 1 <= self.modifiers <= 7
                or type(self.key) is not int or self.key not in KEY_NAMES):
            raise ValueError('Выбери Ctrl, Alt или Shift вместе с буквой, цифрой, пробелом или F1–F24.')

    @property
    def label(self):
        names = [name for flag, name in ((CTRL, 'Ctrl'), (ALT, 'Alt'), (SHIFT, 'Shift'))
                 if self.modifiers & flag]
        return '+'.join([*names, KEY_NAMES[self.key]])


DEFAULT_HOTKEY = Hotkey(CTRL | ALT, ord('T'))


def load_hotkey(path):
    return load_preferences(path)[0]


def read_settings(path):
    try:
        settings = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError, TypeError):
        settings = {}
    return settings if isinstance(settings, dict) else {}


def load_preferences(path):
    settings = read_settings(path)
    try:
        shortcut = Hotkey(settings.get('modifiers'), settings.get('key'))
    except ValueError:
        shortcut = DEFAULT_HOTKEY
    return shortcut, 'dark' if settings.get('theme') == 'dark' else 'light'


def save_hotkey(path, hotkey):
    save_preferences(path, hotkey, load_preferences(path)[1])


def save_preferences(path, hotkey, theme, *, auto_translate=None, update_notifications=None, store_history=None, desktop=None):
    changes = {**asdict(hotkey), 'theme': theme}
    if auto_translate is not None:
        changes['auto_translate'] = auto_translate
    if update_notifications is not None:
        changes['update_notifications'] = update_notifications
    if store_history is not None:
        changes['store_history'] = store_history
    if desktop:
        changes.update(desktop)
    save_settings(path, changes)


def load_source_language(path):
    return normalize_language(read_settings(path).get('source_language'))


def save_source_language(path, code):
    save_settings(path, {'source_language': normalize_language(code)})


def save_settings(path, changes):
    path = Path(path)
    settings = read_settings(path)
    settings.update(changes)
    temporary = NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False)
    try:
        with temporary:
            json.dump(settings, temporary)
        os.replace(temporary.name, path)
    finally:
        Path(temporary.name).unlink(missing_ok=True)
