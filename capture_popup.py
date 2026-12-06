import ctypes
from ctypes import wintypes
import textwrap
import tkinter as tk
from tkinter import font, ttk


USER32 = ctypes.WinDLL('user32', use_last_error=True)
KERNEL32 = ctypes.WinDLL('kernel32', use_last_error=True)
POPUP_OUTSIDE_CLICK = 0x8002
MOUSE_BUTTON_DOWN = (0x0201, 0x0204, 0x0207, 0x020B)
MOUSE_HOOK = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)


class MonitorInfo(ctypes.Structure):
    _fields_ = [('size', wintypes.DWORD), ('monitor', wintypes.RECT),
                ('work', wintypes.RECT), ('flags', wintypes.DWORD)]


USER32.MonitorFromRect.argtypes = [ctypes.POINTER(wintypes.RECT), wintypes.DWORD]
USER32.MonitorFromRect.restype = wintypes.HANDLE
USER32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MonitorInfo)]
USER32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
USER32.GetAncestor.restype = wintypes.HWND
USER32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                               ctypes.c_int, ctypes.c_int, wintypes.UINT]
USER32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
USER32.WindowFromPoint.argtypes = [wintypes.POINT]
USER32.WindowFromPoint.restype = wintypes.HWND
USER32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
USER32.SetWindowsHookExW.argtypes = [ctypes.c_int, MOUSE_HOOK, wintypes.HINSTANCE, wintypes.DWORD]
USER32.SetWindowsHookExW.restype = wintypes.HANDLE
USER32.CallNextHookEx.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
USER32.CallNextHookEx.restype = ctypes.c_ssize_t
USER32.UnhookWindowsHookEx.argtypes = [wintypes.HANDLE]
KERNEL32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
KERNEL32.GetModuleHandleW.restype = wintypes.HMODULE


def monitor_work_area(window, selection):
    rect = wintypes.RECT(*selection)
    monitor = USER32.MonitorFromRect(ctypes.byref(rect), 2)
    info = MonitorInfo(size=ctypes.sizeof(MonitorInfo))
    if monitor and USER32.GetMonitorInfoW(monitor, ctypes.byref(info)):
        return info.work.left, info.work.top, info.work.right, info.work.bottom
    return 0, 0, window.winfo_screenwidth(), window.winfo_screenheight()


def popup_position(selection, area, size, gap=8):
    left, top, right, bottom = selection
    work_left, work_top, work_right, work_bottom = area
    width, height = size
    below, above = bottom + gap, top - gap - height
    if below + height <= work_bottom:
        x, y = left, below
    elif above >= work_top:
        x, y = left, above
    elif right + gap + width <= work_right:
        x, y = right + gap, top
    elif left - gap - width >= work_left:
        x, y = left - gap - width, top
    else:
        x, y = left, below if work_bottom - bottom >= top - work_top else above
    return (max(work_left, min(x, work_right - width)),
            max(work_top, min(y, work_bottom - height)))


class OutsideClick:
    def __init__(self, owner, handle, *excluded):
        self.owner = owner
        self.handle = handle
        self.protected = (handle, *excluded)
        self.callback = MOUSE_HOOK(self.on_mouse)
        self.hook = USER32.SetWindowsHookExW(14, self.callback, KERNEL32.GetModuleHandleW(None), 0)

    def on_mouse(self, code, message, data):
        if code == 0 and message in MOUSE_BUTTON_DOWN:
            point = wintypes.POINT.from_address(data)
            clicked_root = USER32.GetAncestor(USER32.WindowFromPoint(point), 2)
            area = wintypes.RECT()
            inside = any(clicked_root == USER32.GetAncestor(handle, 2)
                         and USER32.GetWindowRect(handle, ctypes.byref(area))
                         and area.left <= point.x < area.right and area.top <= point.y < area.bottom
                         for handle in self.protected)
            if not inside:
                USER32.PostMessageW(self.owner, POPUP_OUTSIDE_CLICK, self.handle, 0)
        return USER32.CallNextHookEx(None, code, message, data)

    def close(self):
        if self.hook:
            USER32.UnhookWindowsHookEx(self.hook)
            self.hook = None


class CapturePopup:
    def __init__(self, master, selection, palette, copy, open_full, close):
        self.selection = selection
        self.area = monitor_work_area(master, selection)
        self.window = tk.Toplevel(master)
        self.window.withdraw()
        self.window.overrideredirect(True)
        self.window.attributes('-topmost', True)
        self.window.attributes('-alpha', 0)
        self.window.bind('<Escape>', lambda _: close())
        border = tk.Frame(self.window, background=palette['border'], padx=1, pady=1)
        border.pack(fill='both', expand=True)
        frame = ttk.Frame(border, padding=8)
        frame.pack(fill='both', expand=True)
        header = ttk.Frame(frame)
        header.pack(fill='x', pady=(0, 6))
        ttk.Label(header, text='Перевод', font=('Segoe UI Semibold', 11)).pack(side='left')
        ttk.Button(header, text='×', width=2, command=close).pack(side='right')
        ttk.Button(header, text='В окно', command=open_full).pack(side='right', padx=4)
        self.copy_button = ttk.Button(header, text='Скопировать', command=copy, state='disabled')
        self.copy_button.pack(side='right', padx=4)
        editor = ttk.Frame(frame)
        editor.pack(fill='both', expand=True)
        self.font = font.Font(root=master, family='Segoe UI', size=12)
        self.text = tk.Text(editor, state='disabled', wrap='word', height=1, width=1,
                            font=self.font, relief='flat', highlightthickness=0, padx=8, pady=7,
                            background=palette['surface'], foreground=palette['text'],
                            selectbackground=palette['accent'], selectforeground='white')
        scroll = ttk.Scrollbar(editor, command=self.text.yview)
        self.text.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        self.text.pack(side='left', fill='both', expand=True)
        self.width = min(520, self.area[2] - self.area[0])
        self.show('Распознаю текст…')
        self.window.attributes('-alpha', 1)
        self.window.focus_force()
        self.handle = USER32.GetAncestor(self.window.winfo_id(), 2)
        self.outside_click = OutsideClick(USER32.GetAncestor(master.winfo_id(), 2), self.handle)
        self.focus_job = None
        if not self.outside_click.hook:
            self.window.bind('<FocusOut>', lambda _: self.check_focus_later(close))

    def check_focus_later(self, close):
        if self.focus_job is not None:
            return

        def check():
            self.focus_job = None
            focused = self.window.focus_displayof()
            if focused is None or focused.winfo_toplevel() != self.window:
                close()

        self.focus_job = self.window.after_idle(check)

    def show(self, text, ready=False):
        self.text.configure(state='normal')
        self.text.delete('1.0', 'end')
        self.text.insert('1.0', text)
        self.text.configure(state='disabled')
        self.copy_button.configure(state='normal' if ready else 'disabled')
        columns = max(10, (self.width - 55) // max(1, self.font.measure('н')))
        lines = sum(max(1, len(textwrap.wrap(line, width=columns))) for line in text.split('\n'))
        self.text.configure(height=max(2, min(lines, 12)))
        self.window.update_idletasks()
        height = min(self.window.winfo_reqheight(), self.area[3] - self.area[1])
        x, y = popup_position(self.selection, self.area, (self.width, height))
        self.window.deiconify()
        handle = USER32.GetAncestor(self.window.winfo_id(), 2)
        USER32.SetWindowPos(handle, wintypes.HWND(-1), x, y, self.width, height, 0x0050)

    def destroy(self):
        self.outside_click.close()
        if self.focus_job is not None:
            self.window.after_cancel(self.focus_job)
        self.window.destroy()
