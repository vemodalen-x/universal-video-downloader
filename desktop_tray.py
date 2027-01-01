"""Optional Windows tray icon, owned and pumped on the Tk thread."""

from __future__ import annotations

import ctypes as ct
from ctypes import wintypes as wt


class _Icon(ct.Structure):
    # NOTIFYICONDATAW V2 ends after dwInfoFlags. Only message, icon and tip are used.
    _fields_ = [
        ("size", wt.DWORD), ("window", wt.HWND), ("id", wt.UINT), ("flags", wt.UINT),
        ("message", wt.UINT), ("icon", wt.HICON), ("tip", wt.WCHAR * 128),
        ("state", wt.DWORD), ("mask", wt.DWORD), ("info", wt.WCHAR * 256),
        ("version", wt.UINT), ("title", wt.WCHAR * 64), ("info_flags", wt.DWORD),
    ]


def _api(dll, name, result, *args):
    fn = getattr(dll, name)
    fn.argtypes = args
    fn.restype = result
    return fn


class TrayIcon:
    """A separate hidden native window keeps Tk's own window procedure untouched."""

    def __init__(self, path, number):
        user = ct.WinDLL("user32", use_last_error=True)
        shell = ct.WinDLL("shell32", use_last_error=True)
        handle, msg = wt.HWND, (wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
        proc = ct.WINFUNCTYPE(ct.c_ssize_t, *msg)
        create = _api(user, "CreateWindowExW", handle, wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
                      ct.c_int, ct.c_int, ct.c_int, ct.c_int, handle, wt.HMENU, wt.HINSTANCE, ct.c_void_p)
        load = _api(user, "LoadImageW", wt.HICON, wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ct.c_int, ct.c_int, wt.UINT)
        self._destroy = _api(user, "DestroyWindow", wt.BOOL, handle)
        self._free = _api(user, "DestroyIcon", wt.BOOL, wt.HICON)
        self._notify = _api(shell, "Shell_NotifyIconW", wt.BOOL, wt.DWORD, ct.POINTER(_Icon))
        self._replace = _api(user, "SetWindowLongPtrW", ct.c_void_p, handle, ct.c_int, ct.c_void_p)
        self._call = _api(user, "CallWindowProcW", ct.c_ssize_t, ct.c_void_p, *msg)
        self._restart = _api(user, "RegisterWindowMessageW", wt.UINT, wt.LPCWSTR)("TaskbarCreated")
        self._callback = proc(self._message)
        self.restore = False
        self._prefix = f"下载中心 · 项目 {number}"
        self._previous = None
        self._added = False
        self.data = _Icon(size=ct.sizeof(_Icon), id=1, flags=7, message=0x8001, tip=self._prefix)
        try:
            self.data.icon = load(None, str(path), 1, 16, 16, 0x10)
            self.data.window = create(0x80, "STATIC", "", 0x80000000, 0, 0, 0, 0, None, None, None, None)
            if not self.data.window or not self.data.icon or not self._restart:
                raise OSError("托盘初始化失败")
            self._previous = self._replace(self.data.window, -4, self._callback)
            if not self._previous or not self._notify(0, ct.byref(self.data)):
                raise OSError("托盘不可用")
            self._added = True
        except Exception:
            self.close()
            raise

    def _message(self, hwnd, msg, key, value):
        # Never call Tcl from a native callback; the next Tk tick performs the restore.
        if msg == self._restart or msg == self.data.message and value in (0x202, 0x205, 0x400, 0x401):
            self.restore = True
            return 0
        return self._call(self._previous, hwnd, msg, key, value)

    def update(self, text):
        tip = f"{self._prefix}\n全部项目 · {text}"[:120]
        if self.data.tip == tip:
            return True
        self.data.tip = tip
        return bool(self._notify(1, ct.byref(self.data)))

    def close(self):
        if self._added:
            self._notify(2, ct.byref(self.data))
            self._added = False
        if self.data.window:
            if self._previous:
                self._replace(self.data.window, -4, self._previous)
            self._destroy(self.data.window)
            self.data.window = None
        if self.data.icon:
            self._free(self.data.icon)
            self.data.icon = None
        self._callback = None
