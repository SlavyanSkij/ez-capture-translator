import ctypes
from ctypes import wintypes
from pathlib import PureWindowsPath

from PIL import Image, ImageChops


USER32 = ctypes.WinDLL('user32', use_last_error=True)
KERNEL32 = ctypes.WinDLL('kernel32', use_last_error=True)
USER32.GetForegroundWindow.restype = wintypes.HWND
USER32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
USER32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
USER32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
KERNEL32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
KERNEL32.OpenProcess.restype = wintypes.HANDLE
KERNEL32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                              ctypes.POINTER(wintypes.DWORD)]
KERNEL32.CloseHandle.argtypes = [wintypes.HANDLE]


def foreground_window():
    return USER32.GetForegroundWindow()


def window_profile(handle):
    if not handle:
        return ''
    process_id = wintypes.DWORD()
    USER32.GetWindowThreadProcessId(handle, ctypes.byref(process_id))
    process = KERNEL32.OpenProcess(0x1000, False, process_id.value)
    if not process:
        return ''
    try:
        path = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(path))
        if KERNEL32.QueryFullProcessImageNameW(process, 0, path, ctypes.byref(size)):
            return PureWindowsPath(path.value).name.casefold()
        return ''
    finally:
        KERNEL32.CloseHandle(process)


def client_bounds(handle):
    rect, origin = wintypes.RECT(), wintypes.POINT()
    if (handle and USER32.GetClientRect(handle, ctypes.byref(rect))
            and USER32.ClientToScreen(handle, ctypes.byref(origin))):
        return origin.x, origin.y, origin.x + rect.right, origin.y + rect.bottom
    return None


def relative_region(region, window):
    if window is None:
        return None
    left, top, right, bottom = window
    x1, y1, x2, y2 = region
    if left <= x1 < x2 <= right and top <= y1 < y2 <= bottom:
        return [(x1 - left) / (right - left), (y1 - top) / (bottom - top),
                (x2 - left) / (right - left), (y2 - top) / (bottom - top)]
    return None


def restore_region(relative, window):
    if (window is None or not isinstance(relative, (list, tuple)) or len(relative) != 4
            or any(type(value) not in (int, float) or not 0 <= value <= 1 for value in relative)):
        return None
    left, top, right, bottom = window
    x1, y1, x2, y2 = relative
    region = (left + round(x1 * (right - left)), top + round(y1 * (bottom - top)),
              left + round(x2 * (right - left)), top + round(y2 * (bottom - top)))
    return region if region[2] - region[0] >= 5 and region[3] - region[1] >= 5 else None


class RegionWatcher:
    def __init__(self):
        self.previous = None
        self.emitted = None
        self.changed_at = None
        self.settled_at = None

    @staticmethod
    def different(first, second):
        if first is None:
            return True
        histogram = ImageChops.difference(first, second).histogram()
        # A changed digit can occupy too few pixels to affect the average.
        if sum(histogram[80:]) >= 16:
            return True
        total = sum(level * count for level, count in enumerate(histogram))
        return total > 1.7 * second.width * second.height

    def ready(self, image, now):
        current = image.convert('L').resize((160, 64), Image.Resampling.BILINEAR)
        changed = self.different(self.previous, current)
        self.previous = current
        if changed:
            self.settled_at = now
        if not self.different(self.emitted, current):
            self.changed_at = None
            return False
        if self.changed_at is None:
            self.changed_at = now
            return False
        age = now - self.changed_at
        if (not changed and now - self.settled_at >= 0.45) or age >= 2.5:
            self.emitted = current
            self.changed_at = None
            return True
        return False
