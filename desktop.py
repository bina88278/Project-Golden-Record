'''
Function:
    Desktop window launcher for the Soundtrack player.
    Runs the Flask backend in a background thread and shows the UI inside a
    native Windows window (WebView2), so it behaves like a normal desktop app
    instead of a browser tab. Closing the window shuts everything down.
'''
import os
import ctypes
import logging
import socket
import subprocess
import threading
import time
import webbrowser
from urllib.request import urlopen

import webview

from app import app
import taskbar_preview

logger = logging.getLogger('soundtrack.desktop')

HERE = os.path.dirname(os.path.abspath(__file__))
ICON = os.path.join(HERE, 'voyager.ico')
TITLE = 'Voyager'
PORT = int(os.environ.get('PORT', 5000))
BASE = f'http://127.0.0.1:{PORT}'

EDGE_PATHS = (
    r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
    r'C:\Program Files\Microsoft\Edge\Application\msedge.exe',
)


def _dbg_log(msg):
    '''临时排查：拖拽相关的几行记录，写在 %TEMP%\\drag_dbg.log。'''
    try:
        path = os.path.join(os.environ.get('TEMP', '.'), 'drag_dbg.log')
        with open(path, 'a', encoding='utf-8') as fh:
            fh.write('%s %s\n' % (time.strftime('%H:%M:%S'), msg))
    except Exception:
        pass


NO_WINDOW = 0x08000000   # CREATE_NO_WINDOW，别弹出黑框


def port_in_use(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.4)
        return s.connect_ex(('127.0.0.1', port)) == 0


def port_owner_pid(port):
    '''谁在监听这个端口。拿不到就返回 0。'''
    try:
        out = subprocess.check_output(['netstat', '-ano'], text=True,
                                      timeout=8, creationflags=NO_WINDOW)
    except Exception:
        return 0
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[0].upper() == 'TCP' \
                and parts[1].endswith(':%d' % port) and parts[3].upper() == 'LISTENING':
            try:
                return int(parts[4])
            except ValueError:
                return 0
    return 0


def window_for_pid(pid):
    '''这个进程现在还有没有可见的 Voyager 窗口。'''
    return any(p == pid for _h, title, p in _top_level_windows())


def wait_server(timeout=25):
    end = time.time() + timeout
    while time.time() < end:
        try:
            with urlopen(BASE + '/', timeout=1.5) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.25)
    return False


def _top_level_windows():
    '''Visible top-level windows as (hwnd, title, pid).'''
    user32 = ctypes.windll.user32
    found = []
    enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def _visit(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            pid = ctypes.c_ulong()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            found.append((hwnd, buf.value, pid.value))
        return True

    user32.EnumWindows(enum_proc(_visit), 0)
    return found


def apply_window_icon():
    '''Give the native window and its taskbar button the Spotify icon.'''
    user32 = ctypes.windll.user32
    user32.LoadImageW.restype = ctypes.c_void_p
    user32.LoadImageW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint,
                                  ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    user32.SendMessageW.restype = ctypes.c_void_p
    user32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                    ctypes.c_void_p, ctypes.c_void_p]

    IMAGE_ICON, LR_LOADFROMFILE = 1, 0x00000010
    WM_SETICON, ICON_SMALL, ICON_BIG = 0x0080, 0, 1
    own_pid = os.getpid()
    hwnd = 0
    for _ in range(80):
        hwnd = next((h for h, title, pid in _top_level_windows() if pid == own_pid), 0)
        if hwnd:
            break
        time.sleep(0.25)
    if not hwnd:
        return
    big = (user32.GetSystemMetrics(11), user32.GetSystemMetrics(12))
    small = (user32.GetSystemMetrics(49), user32.GetSystemMetrics(50))
    for index, (width, height) in ((ICON_BIG, big), (ICON_SMALL, small)):
        handle = user32.LoadImageW(None, ICON, IMAGE_ICON, width, height, LR_LOADFROMFILE)
        if handle:
            user32.SendMessageW(hwnd, WM_SETICON, index, handle)


def install_taskbar_preview():
    '''任务栏悬停卡片底部那排按钮：上一首 / 播放暂停 / 下一首。

    QQ 音乐的任务栏预览就是这个做法（系统的 Thumbnail Toolbar），
    卡片外壳、顶部文字、中间缩略图都由 Windows 自己画，我们只挂三个按钮。
    '''
    own_pid = os.getpid()
    hwnd = 0
    for _ in range(80):
        hwnd = next((h for h, _title, pid in _top_level_windows() if pid == own_pid), 0)
        if hwnd:
            break
        time.sleep(0.25)
    if not hwnd:
        logger.warning('找不到窗口句柄，任务栏预览按钮没装上')
        return

    def run_js(code):
        def _run():
            try:
                if webview.windows:
                    webview.windows[0].evaluate_js(code)
            except Exception:
                logger.debug('任务栏按钮执行失败：%s', code, exc_info=True)
        return _run

    preview = taskbar_preview.instance(os.path.join(HERE, 'static', 'ui'))
    if not preview:
        return
    time.sleep(1.2)          # 等窗口真正显示，任务栏那边才认这张缩略图
    preview.install(hwnd, run_js('step(-1)'),
                    run_js("document.getElementById('playBtn').click()"),
                    run_js('step(1)'), tooltip=TITLE)


def boot_after_gui():
    '''窗口起来之后要做的原生小活：图标、任务栏预览按钮、补注 js 桥。'''
    apply_window_icon()
    try:
        install_taskbar_preview()
    except Exception:
        logger.exception('任务栏预览安装失败')
    _ensure_js_bridge()


def _ensure_js_bridge():
    '''页面一可用就自己把 pywebview 的 js 桥注进去。

    pywebview 只在 WebView2 的 NavigationCompleted（整页 load 完成）里注入
    window.pywebview。本页有几张外链图片指向 wikimedia，在国内被卡到超时，
    load 事件迟迟不完成 → 桥永远不注入 → 拖动、关闭、最小化、歌名同步全哑，
    但网页自己的点击照常。这里不等 load，只要 DOM 可用就补一次注入。
    '''
    def _run():
        time.sleep(1.0)
        if not webview.windows:
            return
        w = webview.windows[0]

        def js(expr):
            return w.gui.evaluate_js(expr, w.uid, True)

        state = None
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                state = js('document.readyState')
                if state in ('interactive', 'complete'):
                    break
            except Exception:
                pass
            time.sleep(0.25)

        try:
            if js('typeof window.pywebview') == 'object':
                return
        except Exception:
            pass

        try:
            from webview.util import inject_pywebview
            inject_pywebview('edgechromium', w)
            logger.info('js 桥已补注入（readyState=%s）', state)
        except Exception:
            logger.exception('补注入 js 桥失败')
    threading.Thread(target=_run, daemon=True).start()


def quit_soon(delay=0.45):
    '''关窗后把进程退干净。

    pywebview 的 winforms 消息循环不一定随窗口销毁而结束，会留下一个没有窗口、
    却仍占着 5000 端口的僵尸进程；下次打开时程序以为后端已在跑，直接连过去，
    js_api 桥就失效——拖动、最小化、关闭全哑，只有网页自己的点击还灵。
    '''
    def _run():
        time.sleep(delay)
        os._exit(0)
    threading.Thread(target=_run, daemon=True).start()


class WindowApi:
    '''Bridge for the frameless title bar drawn inside the page.'''

    def __init__(self):
        self._hwnd = 0
        self._fs = False
        self._px = None
        self._win_x = 0
        self._win_y = 0
        self._win_w = 1280
        self._win_h = 830

    def _find(self):
        own_pid = os.getpid()
        return next((h for h, title, pid in _top_level_windows() if pid == own_pid), 0)

    def drag(self):
        try:
            user32 = ctypes.windll.user32
            user32.ReleaseCapture()
            user32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                            ctypes.c_void_p, ctypes.c_void_p]
            self._hwnd = self._hwnd or self._find()
            if self._hwnd:
                user32.SendMessageW(self._hwnd, 0x00A1, 2, 0)  # WM_NCLBUTTONDOWN, HTCAPTION
        except Exception:
            logger.exception('drag failed')

    def pos(self):
        """返回窗口左上角的屏幕坐标。"""
        try:
            if webview.windows:
                w = webview.windows[0]
                return [int(w.x), int(w.y)]
        except Exception:
            logger.exception('pos failed')
        return [0, 0]

    def move_to(self, x, y):
        """把窗口左上角移到指定屏幕坐标（无边框拖拽用）。"""
        try:
            if webview.windows:
                webview.windows[0].move(int(x), int(y))
        except Exception:
            logger.exception('move_to failed')

    def move_by(self, dx, dy):
        """按屏幕像素增量移动窗口（无边框窗口拖拽用）。"""
        try:
            if webview.windows:
                w = webview.windows[0]
                w.move(int(w.x + dx), int(w.y + dy))
        except Exception:
            logger.exception('move_by failed')

    def start_drag(self):
        """原生拖拽：捕获鼠标后按光标位移直接搬窗口，保证 1:1 跟手。"""
        try:
            user32 = ctypes.windll.user32

            class POINT(ctypes.Structure):
                _fields_ = [('x', ctypes.c_long), ('y', ctypes.c_long)]

            class RECT(ctypes.Structure):
                _fields_ = [('left', ctypes.c_long), ('top', ctypes.c_long),
                            ('right', ctypes.c_long), ('bottom', ctypes.c_long)]

            user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                            ctypes.c_int, ctypes.c_int,
                                            ctypes.c_int, ctypes.c_int, ctypes.c_uint]
            user32.SetWindowPos.restype = ctypes.c_bool
            user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
            user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(RECT)]

            self._hwnd = self._hwnd or self._find()
            hwnd = self._hwnd
            if not hwnd:
                _dbg_log('drag: hwnd 未找到，放弃')
                return

            pt = POINT()
            rect = RECT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
            start_cx, start_cy = pt.x, pt.y
            base_x, base_y = rect.left, rect.top

            _dbg_log('drag start hwnd=%s cursor=(%d,%d) win=(%d,%d)' %
                     (hwnd, start_cx, start_cy, base_x, base_y))

            user32.SetCapture(hwnd)
            try:
                steps = 0
                while user32.GetAsyncKeyState(0x01) & 0x8000:
                    user32.GetCursorPos(ctypes.byref(pt))
                    nx = base_x + (pt.x - start_cx)
                    ny = base_y + (pt.y - start_cy)
                    user32.SetWindowPos(hwnd, None, nx, ny, 0, 0,
                                        0x0001 | 0x0004)  # NOSIZE | NOZORDER
                    steps += 1
                    time.sleep(0.006)
                _dbg_log('drag end steps=%d' % steps)
            finally:
                user32.ReleaseCapture()
        except Exception:
            logger.exception('start_drag failed')

    def _rect(self):
        """窗口矩形 (left, top, right, bottom)，全屏前记下来，退出时还原。"""
        try:
            user32 = ctypes.windll.user32

            class RECT(ctypes.Structure):
                _fields_ = [('left', ctypes.c_long), ('top', ctypes.c_long),
                            ('right', ctypes.c_long), ('bottom', ctypes.c_long)]

            user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(RECT)]
            self._hwnd = self._hwnd or self._find()
            rect = RECT()
            if self._hwnd and user32.GetWindowRect(self._hwnd, ctypes.byref(rect)):
                dpi = 96
                try:
                    dpi = int(user32.GetDpiForWindow(self._hwnd) or 96)
                except Exception:
                    dpi = 96
                s = dpi / 96.0
                return (int(rect.left / s), int(rect.top / s),
                        int((rect.right - rect.left) / s), int((rect.bottom - rect.top) / s))
        except Exception:
            logger.exception('_rect failed')
        return None

    def _set_border(self, hwnd, none=True):
        """全屏时去掉 Windows 11 那圈 1px 的窗口描边，否则四周会有一条发亮的细缝。"""
        try:
            dwm = ctypes.windll.dwmapi
            # DWMWA_BORDER_COLOR = 34；DWMWA_COLOR_NONE = 0xFFFFFFFE，DEFAULT = 0xFFFFFFFF
            val = ctypes.c_uint(0xFFFFFFFE if none else 0xFFFFFFFF)
            dwm.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), ctypes.c_uint(34),
                                      ctypes.byref(val), ctypes.sizeof(val))
            # 圆角也一并关掉，全屏时四角要保持直角
            pref = ctypes.c_int(1 if none else 2)      # 1 = DONOTROUND, 2 = ROUND
            dwm.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), ctypes.c_uint(33),
                                      ctypes.byref(pref), ctypes.sizeof(pref))
        except Exception:
            logger.debug('border tweak failed', exc_info=True)

    def _win_rect_px(self, hwnd):
        """窗口当前物理像素矩形 (left, top, right, bottom)。"""
        try:
            user32 = ctypes.windll.user32

            class RECT(ctypes.Structure):
                _fields_ = [('left', ctypes.c_long), ('top', ctypes.c_long),
                            ('right', ctypes.c_long), ('bottom', ctypes.c_long)]

            user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(RECT)]
            r = RECT()
            if user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(r)):
                return (r.left, r.top, r.right, r.bottom)
        except Exception:
            logger.exception('_win_rect_px failed')
        return None

    def _monitor_rect_px(self, hwnd):
        """窗口所在显示器的整块物理矩形（含任务栏区域）。"""
        try:
            user32 = ctypes.windll.user32

            class RECT(ctypes.Structure):
                _fields_ = [('left', ctypes.c_long), ('top', ctypes.c_long),
                            ('right', ctypes.c_long), ('bottom', ctypes.c_long)]

            class MONITORINFO(ctypes.Structure):
                _fields_ = [('cbSize', ctypes.c_ulong), ('rcMonitor', RECT),
                            ('rcWork', RECT), ('dwFlags', ctypes.c_ulong)]

            mon = user32.MonitorFromWindow(ctypes.c_void_p(hwnd), 2)  # NEAREST
            mi = MONITORINFO()
            mi.cbSize = ctypes.sizeof(MONITORINFO)
            if user32.GetMonitorInfoW(ctypes.c_void_p(mon), ctypes.byref(mi)):
                return (mi.rcMonitor.left, mi.rcMonitor.top,
                        mi.rcMonitor.right, mi.rcMonitor.bottom)
        except Exception:
            logger.exception('_monitor_rect_px failed')
        return None

    def _topmost(self, hwnd, on=True):
        """临时置顶：动画过程中不能被任务栏压住，退出后立刻取消。"""
        try:
            user32 = ctypes.windll.user32
            user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                            ctypes.c_int, ctypes.c_int,
                                            ctypes.c_int, ctypes.c_int, ctypes.c_uint]
            user32.SetWindowPos.restype = ctypes.c_bool
            user32.SetWindowPos(ctypes.c_void_p(hwnd),
                                ctypes.c_void_p(-1 if on else -2),
                                0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)
        except Exception:
            logger.debug('topmost failed', exc_info=True)

    def _animate_rect(self, hwnd, src, dst, dur=0.32):
        """把窗口从 src 平滑搬到 dst（物理像素），ease-out，约 60fps 逐帧设窗口位置。

        苹果那种全屏的顺滑感来自「窗口本身在动」，而不是窗口瞬间换好尺寸再让内容补动画。
        """
        try:
            user32 = ctypes.windll.user32
            user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                            ctypes.c_int, ctypes.c_int,
                                            ctypes.c_int, ctypes.c_int, ctypes.c_uint]
            user32.SetWindowPos.restype = ctypes.c_bool
            flags = 0x0004 | 0x0010          # NOZORDER | NOACTIVATE
            x0, y0, r0, b0 = src
            x1, y1, r1, b1 = dst
            t0 = time.perf_counter()
            while True:
                t = (time.perf_counter() - t0) / dur
                if t >= 1.0:
                    t = 1.0
                e = 1.0 - (1.0 - t) ** 3
                x = int(round(x0 + (x1 - x0) * e))
                y = int(round(y0 + (y1 - y0) * e))
                w = max(320, int(round((r0 - x0) + ((r1 - x1) - (r0 - x0)) * e)))
                h = max(240, int(round((b0 - y0) + ((b1 - y1) - (b0 - y0)) * e)))
                user32.SetWindowPos(ctypes.c_void_p(hwnd), None, x, y, w, h, flags)
                if t >= 1.0:
                    break
                time.sleep(0.004)
        except Exception:
            logger.exception('_animate_rect failed')

    def set_fullscreen(self, on=True):
        """沉浸模式的真全屏：窗口逐帧长大/缩回，全程有动画，不是一下跳过去。"""
        try:
            if not webview.windows:
                return False
            want = bool(on)
            if want == self._fs:
                return self._fs
            self._hwnd = self._hwnd or self._find()
            hwnd = self._hwnd
            cur = self._win_rect_px(hwnd) if hwnd else None
            if not hwnd or not cur:
                # 拿不到窗口句柄就走老路，至少功能别丢
                w = webview.windows[0]
                w.toggle_fullscreen()
                self._fs = want
                if hwnd:
                    self._set_border(hwnd, want)
                    if want:
                        self._cover_monitor(hwnd)
                return self._fs

            if want:
                self._px = cur
                mon = self._monitor_rect_px(hwnd)
                if not mon:
                    mon = cur
                pad = 2
                self._set_border(hwnd, True)
                self._topmost(hwnd, True)
                user32 = ctypes.windll.user32
                user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                                ctypes.c_int, ctypes.c_int,
                                                ctypes.c_int, ctypes.c_int, ctypes.c_uint]
                user32.SetWindowPos(ctypes.c_void_p(hwnd), None,
                                    mon[0] - pad, mon[1] - pad,
                                    (mon[2] - mon[0]) + pad * 2,
                                    (mon[3] - mon[1]) + pad * 2,
                                    0x0004 | 0x0010)
                self._cover_monitor(hwnd)
                self._fs = True
            else:
                dst = self._px or cur
                user32 = ctypes.windll.user32
                user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                                ctypes.c_int, ctypes.c_int,
                                                ctypes.c_int, ctypes.c_int, ctypes.c_uint]
                user32.SetWindowPos(ctypes.c_void_p(hwnd), None,
                                    dst[0], dst[1],
                                    dst[2] - dst[0], dst[3] - dst[1],
                                    0x0004 | 0x0010)
                self._topmost(hwnd, False)
                self._set_border(hwnd, False)
                self._fs = False
            return self._fs
        except Exception:
            logger.exception('set_fullscreen failed')
        return self._fs

    def _cover_monitor(self, hwnd):
        """再把窗口按显示器整块尺寸摆一次，盖住任务栏那条边，保证四边贴死。"""
        try:
            user32 = ctypes.windll.user32

            class RECT(ctypes.Structure):
                _fields_ = [('left', ctypes.c_long), ('top', ctypes.c_long),
                            ('right', ctypes.c_long), ('bottom', ctypes.c_long)]

            mon = user32.MonitorFromWindow(ctypes.c_void_p(hwnd), 1)   # MONITOR_DEFAULTTOPRIMARY
            rc = RECT()
            user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]

            class MONITORINFO(ctypes.Structure):
                _fields_ = [('cbSize', ctypes.c_ulong), ('rcMonitor', RECT),
                            ('rcWork', RECT), ('dwFlags', ctypes.c_ulong)]

            mi = MONITORINFO()
            mi.cbSize = ctypes.sizeof(MONITORINFO)
            if not user32.GetMonitorInfoW(ctypes.c_void_p(mon), ctypes.byref(mi)):
                return
            mw = mi.rcMonitor.right - mi.rcMonitor.left
            mh = mi.rcMonitor.bottom - mi.rcMonitor.top
            # 向外多铺 2px：Windows 11 的 1px 窗口描边会画在窗口边缘，
            # 多出来的这一圈把描边顶到屏幕外面，视觉上四边才是真正贴死的。
            pad = 2
            user32.SetWindowPos(ctypes.c_void_p(hwnd), ctypes.c_void_p(0),
                                mi.rcMonitor.left - pad, mi.rcMonitor.top - pad,
                                mw + pad * 2, mh + pad * 2,
                                0x0004 | 0x0020 | 0x0040)   # NOZORDER|FRAMECHANGED|SHOWWINDOW
        except Exception:
            logger.debug('cover monitor failed', exc_info=True)

    def minimize(self):
        try:
            if webview.windows:
                webview.windows[0].minimize()
        except Exception:
            logger.exception('minimize failed')

    def set_song(self, text):
        '''窗口标题跟着当前这首走：任务栏悬停卡片顶部显示的就是它（QQ 音乐也是这样）。'''
        try:
            label = str(text or '').strip()[:110]
            if not label:
                return False
            self._hwnd = self._hwnd or self._find()
            if self._hwnd:
                user32 = ctypes.windll.user32
                user32.SetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
                user32.SetWindowTextW(ctypes.c_void_p(self._hwnd), label)
            preview = taskbar_preview.instance()
            if preview:
                preview.set_tooltip(label)
            return True
        except Exception:
            logger.debug('set_song failed', exc_info=True)
            return False

    def set_playing(self, playing):
        '''切换任务栏预览里中间那颗按钮的图标（播放 / 暂停）。'''
        try:
            preview = taskbar_preview.instance()
            if preview:
                preview.update_buttons(bool(playing))
            return True
        except Exception:
            logger.debug('set_playing failed', exc_info=True)
            return False

    def close(self):
        try:
            if webview.windows:
                webview.windows[0].destroy()
        except Exception:
            logger.exception('close failed')
        finally:
            quit_soon()

    def open_url(self, url):
        '''Open a link in Microsoft Edge (fallback: default browser).'''
        try:
            if not (isinstance(url, str) and url.startswith(('http://', 'https://'))):
                return False
            for edge in EDGE_PATHS:
                if os.path.exists(edge):
                    subprocess.Popen([edge, url], close_fds=True)
                    return True
            webbrowser.open(url)
            return True
        except Exception:
            logger.exception('open_url failed')
        return False


def main():
    try:
        os.makedirs(os.path.join(HERE, 'data'), exist_ok=True)
        logging.basicConfig(
            filename=os.path.join(HERE, 'data', 'desktop.log'),
            level=logging.INFO,
            format='%(asctime)s %(levelname)s %(name)s %(message)s',
        )
    except Exception:
        pass

    # Own taskbar identity, so the button shows our icon instead of python's.
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('Soundtrack.Voyager')
    except Exception:
        pass

    already_running = port_in_use(PORT)
    if already_running:
        owner = port_owner_pid(PORT)
        if owner and not window_for_pid(owner):
            # 端口被占、但那个进程已经没有窗口了：上次没退干净的僵尸，清掉自己接管
            logger.warning('端口 %s 被无窗口进程 %s 占用，清理后重新启动', PORT, owner)
            try:
                subprocess.run(['taskkill', '/f', '/pid', str(owner)], timeout=8,
                               creationflags=NO_WINDOW)
            except Exception:
                logger.exception('taskkill 失败')
            for _ in range(24):
                if not port_in_use(PORT):
                    break
                time.sleep(0.15)
            already_running = port_in_use(PORT)
        else:
            logger.info('后端已在运行（pid=%s），本窗口直接连过去', owner)

    if not already_running:
        threading.Thread(
            target=lambda: app.run(host='127.0.0.1', port=PORT, threaded=True,
                                   debug=False, use_reloader=False),
            daemon=True,
        ).start()
        if not wait_server():
            # backend failed to come up: fall back to the system browser
            logger.error('后端没起来，退回系统浏览器')
            webbrowser.open(BASE)
            return

    webview.create_window(
        TITLE,
        BASE + '?v=' + str(int(time.time())),
        width=1280,
        height=830,
        min_size=(1000, 660),
        background_color='#121212',
        text_select=False,
        frameless=True,
        easy_drag=False,
        resizable=True,
        js_api=WindowApi(),
    )
    webview.start(boot_after_gui, gui='edgechromium', private_mode=False)
    # 循环结束就立刻退，别留僵尸占着端口
    os._exit(0)


if __name__ == '__main__':
    main()