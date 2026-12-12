import ctypes
from ctypes import wintypes
import sys
import textwrap
from time import monotonic
import tkinter as tk
from tkinter import font, ttk
from tools_panel import subtitles


USER32 = ctypes.WinDLL('user32', use_last_error=True)
KERNEL32 = ctypes.WinDLL('kernel32', use_last_error=True)
POPUP_OUTSIDE_CLICK = 0x8002
MOUSE_BUTTON_DOWN = (0x0201, 0x0204, 0x0207, 0x020B)
MOUSE_HOOK = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_NOACTIVATE = 0x08000000
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
WDA_EXCLUDEFROMCAPTURE = 0x11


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
USER32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
USER32.GetWindowLongW.restype = wintypes.LONG
USER32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.LONG]
USER32.SetWindowLongW.restype = wintypes.LONG
USER32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
USER32.SetWindowDisplayAffinity.restype = wintypes.BOOL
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


def anchored_position(placement, area, size):
    left, top, right, bottom = area
    width, height = size
    horizontal_gap = max(0, min(16, right - left - width))
    vertical_gap = max(0, min(16, bottom - top - height))
    if placement.endswith('-left'):
        x = left + horizontal_gap
    elif placement.endswith('-right'):
        x = right - width - horizontal_gap
    else:
        x = left + (right - left - width) // 2
    y = top + vertical_gap if placement.startswith('top') else bottom - height - vertical_gap
    return x, y


class OutsideClick:
    def __init__(self, owner, handle, *excluded, bounds_only=False):
        self.owner = owner
        self.handle = handle
        self.protected = (handle, *excluded)
        self.bounds_only = bounds_only
        self.callback = MOUSE_HOOK(self.on_mouse)
        self.hook = USER32.SetWindowsHookExW(14, self.callback, KERNEL32.GetModuleHandleW(None), 0)

    def on_mouse(self, code, message, data):
        if code == 0 and message in MOUSE_BUTTON_DOWN:
            point = wintypes.POINT.from_address(data)
            clicked_root = None if self.bounds_only else USER32.GetAncestor(USER32.WindowFromPoint(point), 2)
            area = wintypes.RECT()
            inside = any((self.bounds_only or clicked_root == USER32.GetAncestor(handle, 2))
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
    def __init__(self, master, selection, palette, copy, open_full, close, *,
                 game_mode=False, font_size=12, opacity=1.0, placement='selection', width=520,
                 click_through=False, overlay=None, animations=False, original=None, speak=None):
        self.selection = selection
        self.area = monitor_work_area(master, selection)
        self.game_mode = game_mode
        self.placement = placement
        self.focus_job = None
        self.outside_click = None
        self.geometry = None
        self.overlay = overlay
        self.opacity = opacity
        self.backdrop = None
        self.click_through = False
        self.fade_job = None
        self.pinned = False
        self.original = original
        self.expanded = False
        self.content = ''
        self.ready = False
        self.window = tk.Toplevel(master)
        self.window.withdraw()
        self.window.overrideredirect(True)
        self.window.attributes('-topmost', True)
        self.window.attributes('-alpha', 0)
        self.window.bind('<Escape>', lambda _: close())
        border = tk.Frame(self.window, background=palette['border'], padx=1, pady=1)
        self.border = border
        border.pack(fill='both', expand=True)
        frame = ttk.Frame(border, padding=8)
        frame.pack(fill='both', expand=True)
        header = ttk.Frame(frame)
        header.pack(fill='x', pady=(0, 6))
        self.pin = ttk.Button(header, text='Закрепить', width=0, command=self.toggle_pin)
        self.pin.pack(side='left')
        ttk.Button(header, text='×', width=2, command=close).pack(side='right')
        ttk.Button(header, text='В окно', command=open_full).pack(side='right', padx=4)
        actions = ttk.Frame(frame)
        actions.pack(side='bottom', fill='x', pady=(6, 0))
        self.copy_button = ttk.Button(actions, text='Копировать', command=copy, state='disabled', width=0)
        self.copy_button.pack(side='right')
        if original:
            self.expand = ttk.Button(actions, text='Оригинал', command=self.toggle_original, width=0)
            self.expand.pack(side='left')
        if speak:
            self.speak_button = ttk.Button(actions, text='Озвучить', command=speak, width=0)
            self.speak_button.pack(side='right', padx=4)
        editor = ttk.Frame(frame)
        editor.pack(fill='both', expand=True)
        self.font = font.Font(root=master, family='Segoe UI', size=font_size)
        self.text = tk.Text(editor, state='disabled', wrap='word', height=1, width=1,
                            font=self.font, relief='flat', highlightthickness=0, padx=8, pady=7,
                            background=palette['surface'], foreground=palette['text'],
                            selectbackground=palette['accent'], selectforeground='white')
        self.text.tag_configure('previous', foreground=palette.get('muted', palette['text']))
        scroll = ttk.Scrollbar(editor, command=self.text.yview)
        self.text.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        self.text.pack(side='left', fill='both', expand=True)
        self.text.bind('<Control-MouseWheel>', self.zoom)
        self.canvas = tk.Canvas(self.window, highlightthickness=0, background='#10151e', width=1)
        self.window.update_idletasks()
        self.width = min(max(width, self.window.winfo_reqwidth()), self.area[2] - self.area[0])
        self.handle = USER32.GetAncestor(self.window.winfo_id(), 2)
        if game_mode:
            self.set_click_through(click_through)
            if sys.getwindowsversion().build >= 19041:
                USER32.SetWindowDisplayAffinity(self.handle, WDA_EXCLUDEFROMCAPTURE)
        self.show('Распознаю текст…')
        enabled = wintypes.BOOL()
        if (animations and not game_mode and USER32.SystemParametersInfoW(
                0x1042, 0, ctypes.byref(enabled), 0) and enabled.value):
            self.fade(monotonic())
        else:
            self.window.attributes('-alpha', 1 if self.backdrop else opacity)
        if not game_mode:
            self.window.focus_force()
        self.outside_click = OutsideClick(USER32.GetAncestor(master.winfo_id(), 2), self.handle,
                                          bounds_only=game_mode)
        if not game_mode and not self.outside_click.hook:
            self.window.bind('<FocusOut>', lambda _: self.check_focus_later(close))

    def fade(self, started):
        progress = min(1, (monotonic() - started) / .15)
        self.window.attributes('-alpha', self.opacity * (1 - (1 - progress) ** 3))
        self.fade_job = self.window.after(16, self.fade, started) if progress < 1 else None

    def zoom(self, event):
        size = self.font.cget('size') + (1 if event.delta > 0 else -1)
        self.font.configure(size=min(32, max(9, size)))
        self.resize()
        return 'break'

    def toggle_pin(self):
        self.pinned = not self.pinned
        self.pin.configure(text='Открепить' if self.pinned else 'Закрепить')

    def toggle_original(self):
        self.expanded = not self.expanded
        self.show(self.content, self.ready)

    def set_overlay(self, overlay):
        self.overlay = overlay
        if self.click_through:
            self.resize()

    def set_click_through(self, enabled):
        self.click_through = enabled
        style = USER32.GetWindowLongW(self.handle, GWL_EXSTYLE)
        if self.game_mode:
            style |= WS_EX_NOACTIVATE
        if enabled:
            style |= WS_EX_TRANSPARENT
        else:
            style &= ~WS_EX_TRANSPARENT
        USER32.SetWindowLongW(self.handle, GWL_EXSTYLE, style)
        if self.overlay and self.game_mode:
            if enabled and self.backdrop is None:
                # Two layers keep the glyphs opaque even when the background fades.
                self.backdrop = tk.Toplevel(self.window, background='#10151e')
                self.backdrop.withdraw()
                self.backdrop.overrideredirect(True)
                self.backdrop.attributes('-topmost', True, '-alpha', 0)
                self.backdrop.update_idletasks()
                self.back_handle = USER32.GetAncestor(self.backdrop.winfo_id(), 2)
                flags = USER32.GetWindowLongW(self.back_handle, GWL_EXSTYLE)
                USER32.SetWindowLongW(self.back_handle, GWL_EXSTYLE, flags | WS_EX_NOACTIVATE | WS_EX_TRANSPARENT)
                if sys.getwindowsversion().build >= 19041:
                    USER32.SetWindowDisplayAffinity(self.back_handle, WDA_EXCLUDEFROMCAPTURE)
                self.border.pack_forget()
                self.canvas.pack(fill='both', expand=True)
                self.window.attributes('-transparentcolor', '#10151e', '-alpha', 1)
            elif not enabled and self.backdrop is not None:
                self.backdrop.destroy()
                self.backdrop = None
                self.window.attributes('-transparentcolor', '', '-alpha', self.opacity)
                self.canvas.pack_forget()
                self.border.pack(fill='both', expand=True)
            if self.geometry:
                self.resize()

    def check_focus_later(self, close):
        if self.focus_job is not None:
            return

        def check():
            self.focus_job = None
            focused = self.window.focus_displayof()
            if not self.pinned and (focused is None or focused.winfo_toplevel() != self.window):
                close()

        self.focus_job = self.window.after_idle(check)

    def show(self, text, ready=False, *, previous_text=''):
        self.content, self.ready = text, ready
        if self.original:
            available = ready and bool(self.original())
            self.expanded = available and self.expanded
            self.expand.configure(text='Скрыть' if self.expanded else 'Оригинал',
                                  state='normal' if available else 'disabled')
            if self.expanded:
                previous_text = self.original() or ''
        if hasattr(self, 'speak_button'):
            self.speak_button.configure(state='normal' if ready else 'disabled')
        self.text.configure(state='normal')
        old = self.text.get('1.0', 'end-1c')
        if text.startswith(old):
            self.text.insert('end', text[len(old):])
        else:
            self.text.delete('1.0', 'end')
            self.text.insert('1.0', text)
            self.text.yview_moveto(0)
        if previous_text:
            previous_text = '\n\n' + previous_text
            self.text.insert('end', previous_text, 'previous')
        self.text.configure(state='disabled')
        self.copy_button.configure(state='normal' if ready else 'disabled')
        self.resize()

    def resize(self):
        if self.backdrop:
            height = subtitles(self.canvas, self.content, self.overlay['size'], self.overlay['color'],
                               self.width, self.area[3] - self.area[1])
        else:
            columns = max(10, (self.width - 55) // max(1, self.font.measure('н')))
            displayed_text = self.text.get('1.0', f'1.0+{columns * 12}c')
            lines = sum(max(1, len(textwrap.wrap(line, width=columns)))
                        for line in displayed_text.split('\n'))
            self.text.configure(height=max(2, min(lines, 12)))
            self.window.update_idletasks()
            height = min(self.window.winfo_reqheight(), self.area[3] - self.area[1])
        size = self.width, height
        if self.placement == 'selection':
            x, y = popup_position(self.selection, self.area, size)
        else:
            x, y = anchored_position(self.placement, self.area, size)
        if self.geometry is None:
            if self.game_mode:
                # Set Tk's mapped state without deiconify's foreground request on Windows.
                self.window.wm_state('normal')
            else:
                self.window.deiconify()
        geometry = x, y, *size
        if self.geometry != geometry and USER32.SetWindowPos(
                self.handle, wintypes.HWND(-1), *geometry, SWP_NOACTIVATE | SWP_SHOWWINDOW):
            self.geometry = geometry
        if self.backdrop:
            if self.backdrop.state() == 'withdrawn':
                self.backdrop.wm_state('normal')
            USER32.SetWindowPos(self.back_handle, self.handle, *geometry, SWP_NOACTIVATE | SWP_SHOWWINDOW)
            self.backdrop.attributes('-alpha', self.overlay['background'] / 100)

    def destroy(self):
        if self.fade_job is not None:
            self.window.after_cancel(self.fade_job)
        if self.outside_click is not None:
            self.outside_click.close()
        if self.focus_job is not None:
            self.window.after_cancel(self.focus_job)
        self.window.destroy()
