import ctypes
from ctypes import wintypes
from time import monotonic


USER32 = ctypes.WinDLL('user32', use_last_error=True)
KERNEL32 = ctypes.WinDLL('kernel32', use_last_error=True)
KEYBOARD_CALLBACK = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
USER32.SetWindowsHookExW.argtypes = [ctypes.c_int, KEYBOARD_CALLBACK, wintypes.HINSTANCE, wintypes.DWORD]
USER32.SetWindowsHookExW.restype = wintypes.HANDLE
USER32.CallNextHookEx.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
USER32.CallNextHookEx.restype = ctypes.c_ssize_t
USER32.UnhookWindowsHookEx.argtypes = [wintypes.HANDLE]
USER32.GetAsyncKeyState.argtypes = [ctypes.c_int]
USER32.GetAsyncKeyState.restype = ctypes.c_short
USER32.GetForegroundWindow.restype = wintypes.HWND
USER32.GetClipboardSequenceNumber.restype = wintypes.DWORD
USER32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
KERNEL32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
KERNEL32.GetModuleHandleW.restype = wintypes.HMODULE

VK_C = ord('C')
CONTROL_KEYS = (0x11, 0xA2, 0xA3)
DOUBLE_COPY_INTERVAL = 0.6


class CopyShortcut:
    def __init__(self, notify):
        self.notify = notify
        self.last_copy = None
        self.c_down = False
        self.callback = KEYBOARD_CALLBACK(self.on_key)
        self.hook = USER32.SetWindowsHookExW(13, self.callback, KERNEL32.GetModuleHandleW(None), 0)

    def on_key(self, code, message, data):
        if code == 0:
            key = wintypes.DWORD.from_address(data).value  # KBDLLHOOKSTRUCT.vkCode
            if key == VK_C:
                if message in (0x0101, 0x0105):
                    self.c_down = False
                elif message == 0x0100 and not self.c_down:
                    self.c_down = True
                    self.copy_pressed()
            elif message in (0x0100, 0x0104) and key not in CONTROL_KEYS:
                self.last_copy = None
        # Always deliver the original keystrokes to the foreground app.
        return USER32.CallNextHookEx(None, code, message, data)

    def copy_pressed(self):
        if (USER32.GetAsyncKeyState(0x11) >= 0
                or any(USER32.GetAsyncKeyState(key) < 0 for key in (0x10, 0x12, 0x5B, 0x5C))):
            self.last_copy = None
            return
        now = monotonic()
        foreground = USER32.GetForegroundWindow()
        if (self.last_copy and foreground and self.last_copy[0] == foreground
                and now - self.last_copy[1] <= DOUBLE_COPY_INTERVAL):
            self.last_copy = None
            point = wintypes.POINT()
            USER32.GetCursorPos(ctypes.byref(point))
            self.notify(foreground, USER32.GetClipboardSequenceNumber(), (point.x, point.y))
        else:
            self.last_copy = (foreground, now)

    def close(self):
        if self.hook:
            USER32.UnhookWindowsHookEx(self.hook)
            self.hook = None
