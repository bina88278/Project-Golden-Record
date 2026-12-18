"""任务栏悬停预览：缩略图上的「上一首 / 播放暂停 / 下一首」三个按钮。

Windows 的任务栏预览卡片（鼠标停在任务栏图标上浮起来的那张）由系统绘制：
卡片外壳、顶部标题、中间缩略图都是系统给的，我们能加的是
  * Thumbnail Toolbar —— 卡片下方那排按钮（QQ 音乐就是这么做的）；
  * 缩略图提示文字（卡片顶部那行字的来源之一）。

纯 ctypes 调 ITaskbarList3，不引入 pywin32 / comtypes。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import os
import threading

logger = logging.getLogger(__name__)

HRESULT = ctypes.c_long
UINT = ctypes.c_uint
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
LRESULT = ctypes.c_ssize_t

CLSID_TaskbarList = "{56FDF344-FD6D-11d0-958A-006097C9A090}"
IID_ITaskbarList3 = "{EA1AFB91-9E28-4B86-90E9-9E9F8A5EEA84}"

CLSCTX_INPROC_SERVER = 1
GWL_WNDPROC = -4
WM_COMMAND = 0x0111
THBN_CLICKED = 0x1800

THB_ICON, THB_TOOLTIP, THB_FLAGS = 0x0002, 0x0004, 0x0008
THBF_ENABLED = 0x0000
IMAGE_ICON, LR_LOADFROMFILE = 1, 0x0010

ID_PREV, ID_PLAY, ID_NEXT = 1001, 1002, 1003


class GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16),
                ("Data3", ctypes.c_uint16), ("Data4", ctypes.c_ubyte * 8)]


class THUMBBUTTON(ctypes.Structure):
    _fields_ = [("dwMask", UINT), ("iId", UINT), ("iBitmap", UINT),
                ("hIcon", ctypes.c_void_p), ("szTip", ctypes.c_wchar * 260),
                ("dwFlags", UINT)]


def _guid(text: str) -> GUID:
    value = GUID()
    ctypes.oledll.ole32.CLSIDFromString(ctypes.c_wchar_p(text), ctypes.byref(value))
    return value


def _com_method(ptr: ctypes.c_void_p, index: int, *argtypes):
    table = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    proto = ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, *argtypes)
    return proto(table[index])


def _trace(msg: str) -> None:
    """临时排查：写 %TEMP%\\tb_dbg.log。"""
    try:
        path = os.path.join(os.environ.get("TEMP", "."), "tb_dbg.log")
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(msg + "\n")
    except Exception:
        pass


class TaskbarPreview:
    def __init__(self, icon_dir: str):
        self.icon_dir = icon_dir
        self.hwnd = 0
        self.ptr = None          # ITaskbarList3 指针（c_void_p 的值）
        self._icons: dict[str, int] = {}
        self._prev_proc = 0
        self._proc_ref = None
        self._handlers = {}
        self._installed = False

    # ---------------------------------------------------------------- COM
    def _make_taskbar_list(self):
        clsid, iid = _guid(CLSID_TaskbarList), _guid(IID_ITaskbarList3)
        ptr = ctypes.c_void_p()
        hr = ctypes.oledll.ole32.CoCreateInstance(
            ctypes.byref(clsid), None, CLSCTX_INPROC_SERVER, ctypes.byref(iid), ctypes.byref(ptr))
        if hr != 0 or not ptr:
            raise OSError(f"CoCreateInstance failed: {hr}")
        self.ptr = ptr
        _com_method(ptr, 3)()          # ITaskbarList::HrInit

    def _icon(self, name: str):
        key = name
        if key in self._icons:
            return self._icons[key]
        path = os.path.join(self.icon_dir, name + ".ico")
        if not os.path.exists(path):
            return 0
        user32 = ctypes.windll.user32
        user32.LoadImageW.restype = ctypes.c_void_p
        user32.LoadImageW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint,
                                      ctypes.c_int, ctypes.c_int, ctypes.c_uint]
        handle = user32.LoadImageW(None, path, IMAGE_ICON, 32, 32, LR_LOADFROMFILE)
        self._icons[key] = handle or 0
        return self._icons[key]

    # ------------------------------------------------------------ buttons
    def _buttons(self, playing: bool):
        spec = [(ID_PREV, "tb_prev", "上一首"),
                (ID_PLAY, "tb_pause" if playing else "tb_play", "暂停" if playing else "播放"),
                (ID_NEXT, "tb_next", "下一首")]
        items = (THUMBBUTTON * len(spec))()
        for index, (button_id, icon_name, tip) in enumerate(spec):
            item = items[index]
            item.dwMask = THB_ICON | THB_TOOLTIP | THB_FLAGS
            item.iId = button_id
            item.hIcon = self._icon(icon_name)
            item.szTip = tip
            item.dwFlags = THBF_ENABLED
        return items

    def add_buttons(self, playing: bool = False):
        items = self._buttons(playing)
        method = _com_method(self.ptr, 15, wt.HWND, UINT, ctypes.POINTER(THUMBBUTTON))
        return method(self.hwnd, len(items), items)

    def update_buttons(self, playing: bool):
        if not self.ptr or not self.hwnd:
            return
        items = self._buttons(playing)
        method = _com_method(self.ptr, 16, wt.HWND, UINT, ctypes.POINTER(THUMBBUTTON))
        method(self.hwnd, len(items), items)

    def set_tooltip(self, text: str):
        if not self.ptr or not self.hwnd:
            return
        try:
            method = _com_method(self.ptr, 19, wt.HWND, ctypes.c_wchar_p)
            method(self.hwnd, text[:250])
        except Exception:
            logger.debug("set thumbnail tooltip failed", exc_info=True)

    def set_thumbnail_clip(self, left: int, top: int, right: int, bottom: int):
        """只让任务栏缩略图显示窗口里的某一块（传 None 可恢复整窗）。"""
        if not self.ptr or not self.hwnd:
            return False
        try:
            class RECT(ctypes.Structure):
                _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                            ("right", ctypes.c_long), ("bottom", ctypes.c_long)]
            rect = RECT(left, top, right, bottom)
            method = _com_method(self.ptr, 20, wt.HWND, ctypes.POINTER(RECT))
            method(self.hwnd, ctypes.byref(rect))
            return True
        except Exception:
            logger.debug("set thumbnail clip failed", exc_info=True)
            return False

    # --------------------------------------------------------- wndproc
    def _install_wndproc(self, on_prev, on_play, on_next):
        user32 = ctypes.windll.user32
        try:
            get_long = user32.GetWindowLongPtrW
            set_long = user32.SetWindowLongPtrW
        except AttributeError:                       # 32 位 Python
            get_long = user32.GetWindowLongW
            set_long = user32.SetWindowLongW
        get_long.restype = ctypes.c_ssize_t
        get_long.argtypes = [wt.HWND, ctypes.c_int]
        set_long.restype = ctypes.c_ssize_t
        set_long.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_ssize_t]
        user32.CallWindowProcW.restype = LRESULT
        user32.CallWindowProcW.argtypes = [ctypes.c_ssize_t, wt.HWND, UINT, WPARAM, LPARAM]

        self._handlers = {ID_PREV: on_prev, ID_PLAY: on_play, ID_NEXT: on_next}
        prev = get_long(self.hwnd, GWL_WNDPROC)
        if not prev:
            return

        def _fire(callback):
            # 不能在窗口过程里直接跑 JS（会等在同一个消息循环上，互锁），丢到线程里去
            threading.Thread(target=callback, daemon=True).start()

        proc_type = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, UINT, WPARAM, LPARAM)

        def _proc(hwnd, msg, wparam, lparam):
            if msg == WM_COMMAND:
                notify = (int(wparam) >> 16) & 0xFFFF
                button_id = int(wparam) & 0xFFFF
                callback = self._handlers.get(button_id)
                if notify == THBN_CLICKED and callback:
                    _fire(callback)
                    return 0
            return user32.CallWindowProcW(prev, hwnd, msg, wparam, lparam)

        self._proc_ref = proc_type(_proc)          # 必须保留引用，否则被回收后窗口会崩
        set_long(self.hwnd, GWL_WNDPROC, ctypes.cast(self._proc_ref, ctypes.c_void_p).value)
        self._prev_proc = prev

    # ------------------------------------------------------------ public
    def install(self, hwnd: int, on_prev, on_play, on_next, tooltip: str = "Voyager"):
        if self._installed:
            return True
        try:
            ctypes.windll.ole32.CoInitialize(None)
            self.hwnd = hwnd
            self._make_taskbar_list()
            hr = self.add_buttons(False)
            if hr != 0:
                logger.warning("ThumbBarAddButtons 返回 0x%08X", hr & 0xFFFFFFFF)
            self._install_wndproc(on_prev, on_play, on_next)
            self.set_tooltip(tooltip)
            self._installed = True
            return True
        except OSError:
            # Windows 11 的任务栏对象只送到 ITaskbarList2，没有 Thumbnail Toolbar，
            # 安静跳过就行，不影响播放器本身。
            self._installed = True
            return False
        except Exception:
            logger.exception("taskbar preview 安装失败")
            return False


_instance: TaskbarPreview | None = None


def instance(icon_dir: str | None = None) -> TaskbarPreview | None:
    global _instance
    if _instance is None and icon_dir:
        _instance = TaskbarPreview(icon_dir)
    return _instance
