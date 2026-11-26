"""Receive Windows Explorer file drops in Tk without an extra Tcl extension.

Only path delivery lives here. The caller decides which files to accept and
whether its current task allows a new import. No file is opened or executed.
"""
from __future__ import annotations

import queue
import sys


# A Win32 window procedure must stay alive as long as Windows can call it.
# Usually the owning App retains FileDrop; this also protects an installed
# callback if a host forgets to keep the return value or adds another subclass.
_LIVE_DROPS = set()


class FileDrop:
    """A closeable file-drop registration; callbacks run on the Tk thread."""

    def __init__(self, root, on_files):
        self.root = root
        self.on_files = on_files
        self.supported = False
        self.error = ''
        self._closed = False
        self._windows = {}
        self._pending = queue.Queue()
        self._poll_job = None
        self._refresh_job = None
        self._map_binding = None
        self._destroy_binding = None
        self._api = None
        self._procedure = None
        self._procedure_address = None
        if sys.platform != 'win32':
            self.error = '当前平台不支持 Windows 文件拖入，请使用导入按钮。'
            return
        try:
            if not callable(on_files):
                raise TypeError('on_files must be callable')
            self._api = _WindowsApi()
            self._procedure = self._api.WNDPROC(self._window_proc)
            self._procedure_address = self._api.ctypes.cast(
                self._procedure, self._api.ctypes.c_void_p).value
            _LIVE_DROPS.add(self)
            root.update_idletasks()
            self._refresh_windows()
            if not self._windows:
                raise OSError('没有可接收文件的窗口')
            self._map_binding = root.bind('<Map>', self._on_map, add='+')
            self._destroy_binding = root.bind('<Destroy>', self._on_destroy, add='+')
            self._poll_job = root.after(40, self._poll)
            self.supported = True
        except Exception as exc:
            self.error = '文件拖入暂不可用：%s。请使用导入按钮。' % exc
            self.close()

    def _on_map(self, _event):
        if not self._closed and self._refresh_job is None:
            self._refresh_job = self.root.after_idle(self._refresh_windows)

    def _on_destroy(self, event):
        if event.widget is self.root:
            self.close()

    def _refresh_windows(self):
        self._refresh_job = None
        if self._closed:
            return
        api = self._api
        # winfo_id is Tk's client HWND; Explorer targets the native wrapper as
        # well as child controls, so register the whole current subtree.
        client = int(self.root.winfo_id())
        wrapper = int(api.user32.GetAncestor(client, 2) or client)  # GA_ROOT
        candidates = [wrapper, client]

        @api.ENUMPROC
        def collect(hwnd, _data):
            candidates.append(int(hwnd))
            return True

        api.user32.EnumChildWindows(wrapper, collect, 0)
        for hwnd in dict.fromkeys(candidates):
            if hwnd in self._windows or not api.user32.IsWindow(hwnd):
                continue
            api.ctypes.set_last_error(0)
            previous = api.set_window_long(hwnd, -4, self._procedure_address)
            if not previous and api.ctypes.get_last_error():
                continue
            self._windows[hwnd] = previous
            api.shell32.DragAcceptFiles(hwnd, True)

    def _read_paths(self, handle):
        api = self._api
        count = int(api.shell32.DragQueryFileW(handle, 0xFFFFFFFF, None, 0))
        if count > 4096:
            raise ValueError('一次拖入的文件过多')
        paths = []
        for index in range(count):
            length = int(api.shell32.DragQueryFileW(handle, index, None, 0))
            if not length:
                continue
            if length > 32767:
                raise ValueError('拖入的文件路径过长')
            buffer = api.ctypes.create_unicode_buffer(length + 1)
            copied = api.shell32.DragQueryFileW(handle, index, buffer, length + 1)
            if copied:
                paths.append(buffer.value)
        return tuple(paths)

    def _window_proc(self, hwnd, message, wparam, lparam):
        api = self._api
        original = self._windows.get(int(hwnd))
        if message == 0x0233:  # WM_DROPFILES
            try:
                if not self._closed:
                    paths = self._read_paths(wparam)
                    if paths:
                        self._pending.put(('files', paths))
            except Exception as exc:
                self._pending.put(('error', exc))
            finally:
                api.shell32.DragFinish(wparam)
            return 0
        result = (api.user32.CallWindowProcW(original, hwnd, message, wparam, lparam)
                  if original else api.user32.DefWindowProcW(hwnd, message, wparam, lparam))
        if message == 0x0082:  # WM_NCDESTROY: no more calls for this HWND.
            self._windows.pop(int(hwnd), None)
            if self._closed and not self._windows:
                _LIVE_DROPS.discard(self)
        return result

    def _poll(self):
        self._poll_job = None
        if self._closed:
            return
        try:
            while not self._closed:
                kind, value = self._pending.get_nowait()
                try:
                    if kind == 'error':
                        raise value
                    self.on_files(value)
                except Exception:
                    # Preserve Tk's normal exception-reporting behavior while
                    # keeping the native WNDPROC small and exception-free.
                    self.root.report_callback_exception(*sys.exc_info())
        except queue.Empty:
            pass
        if not self._closed:
            self._poll_job = self.root.after(40, self._poll)

    def close(self):
        """Unregister safely before destroying the host; idempotent."""
        if self._closed:
            return
        self._closed = True
        self.supported = False
        for job in (self._poll_job, self._refresh_job):
            if job is not None:
                try:
                    self.root.after_cancel(job)
                except Exception:
                    pass
        self._poll_job = self._refresh_job = None
        for sequence, binding in (('<Map>', self._map_binding),
                                  ('<Destroy>', self._destroy_binding)):
            if binding:
                try:
                    self.root.unbind(sequence, binding)
                except Exception:
                    pass
        self._map_binding = self._destroy_binding = None
        api = self._api
        if api is not None:
            for hwnd, previous in list(self._windows.items()):
                if not api.user32.IsWindow(hwnd):
                    self._windows.pop(hwnd, None)
                    continue
                api.shell32.DragAcceptFiles(hwnd, False)
                current = api.get_window_long(hwnd, -4)
                if current == self._procedure_address:
                    api.ctypes.set_last_error(0)
                    result = api.set_window_long(hwnd, -4, previous)
                    if result or not api.ctypes.get_last_error():
                        self._windows.pop(hwnd, None)
                # If another subclass is now above ours, keep its chain intact
                # and retain this callback until WM_NCDESTROY releases it.
        if not self._windows:
            _LIVE_DROPS.discard(self)


class _WindowsApi:
    def __init__(self):
        import ctypes
        from ctypes import wintypes
        self.ctypes = ctypes
        self.user32 = ctypes.WinDLL('user32', use_last_error=True)
        self.shell32 = ctypes.WinDLL('shell32', use_last_error=True)
        intptr = ctypes.c_ssize_t
        uintptr = ctypes.c_size_t
        self.WNDPROC = ctypes.WINFUNCTYPE(intptr, wintypes.HWND, wintypes.UINT,
                                         uintptr, intptr)
        self.ENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, intptr)
        self.get_window_long = (self.user32.GetWindowLongPtrW if ctypes.sizeof(ctypes.c_void_p) == 8
                                else self.user32.GetWindowLongW)
        self.set_window_long = (self.user32.SetWindowLongPtrW if ctypes.sizeof(ctypes.c_void_p) == 8
                                else self.user32.SetWindowLongW)
        self.get_window_long.argtypes = (wintypes.HWND, ctypes.c_int)
        self.get_window_long.restype = intptr
        self.set_window_long.argtypes = (wintypes.HWND, ctypes.c_int, intptr)
        self.set_window_long.restype = intptr
        self.user32.CallWindowProcW.argtypes = (ctypes.c_void_p, wintypes.HWND,
                                                wintypes.UINT, uintptr, intptr)
        self.user32.CallWindowProcW.restype = intptr
        self.user32.DefWindowProcW.argtypes = (wintypes.HWND, wintypes.UINT, uintptr, intptr)
        self.user32.DefWindowProcW.restype = intptr
        self.user32.IsWindow.argtypes = (wintypes.HWND,)
        self.user32.IsWindow.restype = wintypes.BOOL
        self.user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
        self.user32.GetAncestor.restype = wintypes.HWND
        self.user32.EnumChildWindows.argtypes = (wintypes.HWND, self.ENUMPROC, intptr)
        self.user32.EnumChildWindows.restype = wintypes.BOOL
        self.shell32.DragAcceptFiles.argtypes = (wintypes.HWND, wintypes.BOOL)
        self.shell32.DragAcceptFiles.restype = None
        self.shell32.DragQueryFileW.argtypes = (wintypes.HANDLE, wintypes.UINT,
                                                wintypes.LPWSTR, wintypes.UINT)
        self.shell32.DragQueryFileW.restype = wintypes.UINT
        self.shell32.DragFinish.argtypes = (wintypes.HANDLE,)
        self.shell32.DragFinish.restype = None


def install_file_drop(root, on_files):
    """Return a registration with ``supported``, ``error`` and ``close()``.

    Call after building the main UI. Existing and later-mapped child widgets
    receive drops. Keep the result on the host and call close before destroy.
    """
    return FileDrop(root, on_files)
