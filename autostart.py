"""Per-user startup entry for this exact portable installation."""
import winreg

from app_update import LAUNCHER

RUN = r'Software\Microsoft\Windows\CurrentVersion\Run'
NAME = 'EZ Capture Translator'


def command(root):
    return f'"{root / LAUNCHER}" --tray'


def owned_entry(key, root):
    try:
        value, kind = winreg.QueryValueEx(key, NAME)
    except FileNotFoundError:
        return False
    if kind != winreg.REG_SZ or value.casefold() != command(root).casefold():
        raise ValueError('Автозапуск занят другой установкой. Её запись сохранена.')
    return True


def enabled(root):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN, 0, winreg.KEY_QUERY_VALUE) as key:
            return owned_entry(key, root)
    except FileNotFoundError:
        return False


def set_enabled(root, desired):
    if desired and not (root / LAUNCHER).is_file():
        raise ValueError('Для автозапуска запусти установленную версию с EXE.')
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN, 0,
                            winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE) as key:
        if owned_entry(key, root) == desired:
            return
        if desired:
            winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, command(root))
        else:
            winreg.DeleteValue(key, NAME)
