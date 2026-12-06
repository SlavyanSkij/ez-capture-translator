import ctypes
from ctypes import wintypes


USER32 = ctypes.WinDLL('user32', use_last_error=True)
SHELL32 = ctypes.WinDLL('shell32', use_last_error=True)
OPEN, EXIT = 1, 2
NOTIFICATION_CLICK = 0x0405


class IconData(ctypes.Structure):
    _fields_ = [
        ('cbSize', wintypes.DWORD), ('hWnd', wintypes.HWND), ('uID', wintypes.UINT),
        ('uFlags', wintypes.UINT), ('uCallbackMessage', wintypes.UINT), ('hIcon', wintypes.HICON),
        ('szTip', wintypes.WCHAR * 128), ('dwState', wintypes.DWORD), ('dwStateMask', wintypes.DWORD),
        ('szInfo', wintypes.WCHAR * 256), ('uVersion', wintypes.UINT),
        ('szInfoTitle', wintypes.WCHAR * 64), ('dwInfoFlags', wintypes.DWORD),
        ('guidItem', wintypes.DWORD * 4), ('hBalloonIcon', wintypes.HICON),
    ]


SHELL32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(IconData)]
SHELL32.Shell_NotifyIconW.restype = wintypes.BOOL
USER32.LoadIconW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
USER32.LoadIconW.restype = wintypes.HICON
USER32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int,
                            ctypes.c_int, wintypes.UINT]
USER32.LoadImageW.restype = wintypes.HICON
USER32.DestroyIcon.argtypes = [wintypes.HICON]
USER32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
USER32.RegisterWindowMessageW.restype = wintypes.UINT
USER32.CreatePopupMenu.restype = wintypes.HMENU
USER32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.WPARAM, wintypes.LPCWSTR]
USER32.DestroyMenu.argtypes = [wintypes.HMENU]
USER32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
USER32.SetForegroundWindow.argtypes = [wintypes.HWND]
USER32.TrackPopupMenu.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
                                 ctypes.c_int, wintypes.HWND, ctypes.c_void_p]
USER32.TrackPopupMenu.restype = wintypes.UINT
USER32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]


class TrayIcon:
    message = 0x8001

    def __init__(self, handle, title, icon_path):
        self.active = False
        self.restart_message = USER32.RegisterWindowMessageW('TaskbarCreated')
        self.icon = USER32.LoadImageW(None, str(icon_path), 1, 16, 16, 0x10)
        icon = self.icon or USER32.LoadIconW(None, ctypes.c_void_p(32512))
        self.data = IconData(cbSize=ctypes.sizeof(IconData), hWnd=handle, uID=1,
                             uFlags=0x87, uCallbackMessage=self.message, hIcon=icon,
                             szTip=title)

    def add(self):
        self.active = bool(SHELL32.Shell_NotifyIconW(0, ctypes.byref(self.data)))
        if self.active:
            self.data.uVersion = 4
            SHELL32.Shell_NotifyIconW(4, ctypes.byref(self.data))
        return self.active

    def remove(self):
        if self.active:
            SHELL32.Shell_NotifyIconW(2, ctypes.byref(self.data))
            self.active = False
        if self.icon:
            USER32.DestroyIcon(self.icon)
            self.icon = None

    def notify(self, title, text):
        if not self.active:
            return False
        message = IconData(cbSize=ctypes.sizeof(IconData), hWnd=self.data.hWnd, uID=self.data.uID,
                           uFlags=0x10, szInfo=text, szInfoTitle=title, dwInfoFlags=0x91)
        return bool(SHELL32.Shell_NotifyIconW(1, ctypes.byref(message)))

    def choose_menu(self):
        menu = USER32.CreatePopupMenu()
        if not menu:
            return 0
        try:
            USER32.AppendMenuW(menu, 0, OPEN, 'Открыть')
            USER32.AppendMenuW(menu, 0, EXIT, 'Выйти')
            point = wintypes.POINT()
            USER32.GetCursorPos(ctypes.byref(point))
            USER32.SetForegroundWindow(self.data.hWnd)
            return USER32.TrackPopupMenu(menu, 0x0182, point.x, point.y, 0, self.data.hWnd, None)
        finally:
            USER32.PostMessageW(self.data.hWnd, 0, 0, 0)
            USER32.DestroyMenu(menu)
