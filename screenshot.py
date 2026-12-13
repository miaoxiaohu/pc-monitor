# -*- coding: utf-8 -*-
"""
PC 离开自动锁屏 —— 截图模块

功能:
  - 抓取整个虚拟桌面(所有显示器拼成一张大图)
  - 可选把摄像头当前画面叠加到截图右下角
  - 触发方式: 事件触发(有人/无人/锁屏, 状态切换瞬间各一张) + 定时触发
  - 自动清理: 按保留天数 + 最多张数, 超限先删最旧的

实现说明:
  - 抓屏用 Win32 GDI (CreateDCW("DISPLAY") + BitBlt + GetDIBits), 不依赖 mss/Pillow,
    打包成单文件 exe 时不会多出依赖。
  - 摄像头画面直接向主检测线程索取(不另开摄像头, 否则会瓜分画面导致亮度掉一半)。
"""

import os
import time
import glob
import ctypes
import ctypes.wintypes
import threading
import logging

REASON_FACE = "face"      # 有人
REASON_NOFACE = "noface"  # 无人
REASON_LOCK = "lock"      # 锁屏
REASON_TIMER = "timer"    # 定时
REASON_MANUAL = "manual"  # 手动

REASON_TEXT = {
    REASON_FACE: "有人",
    REASON_NOFACE: "无人",
    REASON_LOCK: "锁屏",
    REASON_TIMER: "定时",
    REASON_MANUAL: "手动",
}

SRCCOPY = 0x00CC0020
DIB_RGB_COLORS = 0

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", ctypes.wintypes.DWORD),
        ("biWidth", ctypes.c_long),
        ("biHeight", ctypes.c_long),
        ("biPlanes", ctypes.wintypes.WORD),
        ("biBitCount", ctypes.wintypes.WORD),
        ("biCompression", ctypes.wintypes.DWORD),
        ("biSizeImage", ctypes.wintypes.DWORD),
        ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long),
        ("biClrUsed", ctypes.wintypes.DWORD),
        ("biClrImportant", ctypes.wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", _BITMAPINFOHEADER),
        ("bmiColors", ctypes.wintypes.DWORD * 3),
    ]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.wintypes.DWORD),
        ("rcMonitor", ctypes.wintypes.RECT),
        ("rcWork", ctypes.wintypes.RECT),
        ("dwFlags", ctypes.wintypes.DWORD),
    ]


_DPI_AWARE_DONE = False


def _ensure_dpi_aware():
    """启用 Per-Monitor DPI 感知, 避免高分屏/多屏不同缩放下截屏错位或模糊。"""
    global _DPI_AWARE_DONE
    if _DPI_AWARE_DONE:
        return
    _DPI_AWARE_DONE = True
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _init_gdi():
    """声明 GDI/User32 函数的 argtypes/restype。

    64 位下不声明会把句柄按 32 位 int 转换而随机溢出, 必须写全。
    """
    _ensure_dpi_aware()
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32

    HWND = ctypes.wintypes.HWND
    HDC = ctypes.wintypes.HDC
    HBITMAP = ctypes.wintypes.HBITMAP
    HGDIOBJ = ctypes.wintypes.HGDIOBJ
    UINT = ctypes.wintypes.UINT
    DWORD = ctypes.wintypes.DWORD
    INT = ctypes.c_int

    user32.GetDC.argtypes = [HWND]
    user32.GetDC.restype = HDC
    user32.ReleaseDC.argtypes = [HWND, HDC]
    user32.ReleaseDC.restype = INT
    user32.GetSystemMetrics.argtypes = [INT]
    user32.GetSystemMetrics.restype = INT
    user32.EnumDisplayMonitors.argtypes = [HDC, ctypes.c_void_p, ctypes.c_void_p,
                                            ctypes.c_void_p]
    user32.GetMonitorInfoW.argtypes = [ctypes.wintypes.HMONITOR,
                                       ctypes.POINTER(_MONITORINFO)]
    user32.GetMonitorInfoW.restype = ctypes.wintypes.BOOL

    gdi32.CreateCompatibleDC.argtypes = [HDC]
    gdi32.CreateCompatibleDC.restype = HDC
    gdi32.CreateCompatibleBitmap.argtypes = [HDC, INT, INT]
    gdi32.CreateCompatibleBitmap.restype = HBITMAP
    gdi32.SelectObject.argtypes = [HDC, HGDIOBJ]
    gdi32.SelectObject.restype = HGDIOBJ
    gdi32.BitBlt.argtypes = [HDC, INT, INT, INT, INT, HDC, INT, INT, DWORD]
    gdi32.BitBlt.restype = INT
    gdi32.GetDIBits.argtypes = [HDC, HBITMAP, UINT, UINT, ctypes.c_void_p,
                                ctypes.c_void_p, UINT]
    gdi32.GetDIBits.restype = INT
    gdi32.DeleteObject.argtypes = [HGDIOBJ]
    gdi32.DeleteDC.argtypes = [HDC]
    return user32, gdi32


def enumerate_monitors():
    """返回所有显示器的 (left, top, width, height), 坐标为虚拟桌面坐标。"""
    user32, _ = _init_gdi()
    mons = []

    PROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HMONITOR, ctypes.wintypes.HDC,
                              ctypes.POINTER(ctypes.wintypes.RECT), ctypes.wintypes.LPARAM)

    def cb(hmon, hdc, rect, lparam):
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            r = mi.rcMonitor
            mons.append((r.left, r.top, r.right - r.left, r.bottom - r.top))
        return True

    user32.EnumDisplayMonitors(None, None, PROC(cb), 0)
    if not mons:
        w = user32.GetSystemMetrics(0)
        h = user32.GetSystemMetrics(1)
        mons = [(0, 0, w, h)]
    return mons


def _blit_region(hdc_screen, sx, sy, w, h):
    """从屏幕 DC 的 (sx, sy) 处抓 w*h 像素, 返回 BGR 数组。"""
    import numpy as np
    import cv2

    _, gdi32 = _init_gdi()

    hdc_mem = None
    hbmp = None
    old_obj = None
    try:
        hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
        hbmp = gdi32.CreateCompatibleBitmap(hdc_screen, w, h)
        if not hdc_mem or not hbmp:
            raise RuntimeError("创建绘图设备失败")
        old_obj = gdi32.SelectObject(hdc_mem, hbmp)
        if not gdi32.BitBlt(hdc_mem, 0, 0, w, h, hdc_screen, sx, sy, SRCCOPY):
            raise RuntimeError("BitBlt 抓屏失败")

        buf = (ctypes.c_ubyte * (w * h * 4))()
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h          # 负数 = 自上而下
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0
        lines = gdi32.GetDIBits(hdc_mem, hbmp, 0, h, buf,
                                ctypes.byref(bmi), DIB_RGB_COLORS)
        if lines == 0:
            raise RuntimeError("GetDIBits 读取像素失败")
        arr = np.frombuffer(buf, dtype=np.uint8).reshape(h, w, 4)
        return cv2.cvtColor(arr, cv2.COLOR_BGRA2BGR)
    finally:
        try:
            if hdc_mem and old_obj:
                gdi32.SelectObject(hdc_mem, old_obj)
            if hbmp:
                gdi32.DeleteObject(hbmp)
            if hdc_mem:
                gdi32.DeleteDC(hdc_mem)
        except Exception:
            pass


def capture_desktop():
    """抓取整个虚拟桌面(所有显示器拼接), 返回 BGR numpy 数组。

    必须逐显示器抓: 直接对整块虚拟桌面 BitBlt(源坐标 0,0) 会漏掉位于
    负坐标区域的副屏左上角, 造成"另一个屏幕没画面"。
    """
    import numpy as np

    user32, _ = _init_gdi()

    # 虚拟桌面范围一律由枚举结果自算:
    # GetSystemMetrics(SM_*VIRTUALSCREEN) 与 GetMonitorInfoW 的坐标系可能不一致
    # (DPI 感知状态不同 / 缩放比例不同), 混用会导致画布尺寸和贴图位置错位。
    mons = enumerate_monitors()
    xs = [m[0] for m in mons]
    ys = [m[1] for m in mons]
    xe = [m[0] + m[2] for m in mons]
    ye = [m[1] + m[3] for m in mons]
    vx, vy = min(xs), min(ys)
    vw, vh = max(xe) - vx, max(ye) - vy

    canvas = np.zeros((vh, vw, 3), dtype=np.uint8)
    hdc_screen = user32.GetDC(None)
    if not hdc_screen:
        raise RuntimeError("无法获取屏幕设备上下文")
    try:
        for left, top, w, h in mons:
            try:
                sub = _blit_region(hdc_screen, left, top, w, h)
            except Exception as exc:
                logging.warning("抓屏失败(显示器 %d,%d %dx%d): %s", left, top, w, h, exc)
                continue
            x0, y0 = left - vx, top - vy
            canvas[y0:y0 + h, x0:x0 + w] = sub
    finally:
        try:
            user32.ReleaseDC(None, hdc_screen)
        except Exception:
            pass
    return canvas


def compose(desktop, cam=None, reason=REASON_MANUAL, stamp=None):
    """把摄像头画面叠加到桌面截图右下角, 并在顶部加一条信息栏。"""
    import numpy as np
    import cv2

    img = desktop.copy()
    if cam is not None and getattr(cam, "size", 0):
        ch, cw = cam.shape[:2]
        target_w = min(360, cw)
        scale = target_w / float(cw)
        target_h = max(1, int(ch * scale))
        cam_small = cv2.resize(cam, (target_w, target_h), interpolation=cv2.INTER_LINEAR)
        ih, iw = cam_small.shape[:2]
        ih = min(ih, img.shape[0])
        iw = min(iw, img.shape[1])
        margin = 16
        y0 = max(0, img.shape[0] - ih - margin)
        x0 = max(0, img.shape[1] - iw - margin)
        img[y0:y0 + ih, x0:x0 + iw] = cam_small[:ih, :iw]
        cv2.rectangle(img, (max(0, x0 - 2), max(0, y0 - 2)),
                      (min(img.shape[1] - 1, x0 + iw + 1), min(img.shape[0] - 1, y0 + ih + 1)),
                      (0, 255, 0), 2)
        cv2.putText(img, "CAM", (x0 + 4, y0 + 18), cv2.FONT_HERSHEY_SIMPLEX,
                    0.5, (0, 255, 0), 1, cv2.LINE_AA)

    bar_h = 36
    canvas = np.zeros((img.shape[0] + bar_h, img.shape[1], 3), dtype=np.uint8)
    canvas[bar_h:, :] = img
    canvas[:bar_h, :] = (30, 30, 30)
    if stamp is None:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    text = "%s   REASON=%s" % (stamp, reason)
    cv2.putText(canvas, text, (12, 24), cv2.FONT_HERSHEY_SIMPLEX,
                0.65, (255, 255, 255), 1, cv2.LINE_AA)
    return canvas


class ScreenshotManager(object):
    """截图管理器: 负责抓屏、拼接、存盘与旧图清理。"""

    def __init__(self, cfg, base_dir, get_camera_frame=None):
        self.cfg = dict(cfg or {})
        self.base_dir = base_dir
        self.get_camera_frame = get_camera_frame
        self.enabled = bool(self.cfg.get("screenshot_enabled", False))
        self.lock = threading.Lock()
        self._io_lock = threading.Lock()
        self.stop_event = threading.Event()
        self.thread = None
        self.saved_count = 0
        self.last_path = ""
        self.last_error = ""
        self.last_reason = ""
        self._count_cache = (0.0, None)

    # ---------------------------------------------------------------- 配置
    def update_config(self, cfg):
        with self.lock:
            self.cfg = dict(cfg or {})
            self.enabled = bool(self.cfg.get("screenshot_enabled", False))

    def get_dir(self):
        rel = str(self.cfg.get("screenshot_dir", "shots") or "shots")
        path = rel if os.path.isabs(rel) else os.path.join(self.base_dir, rel)
        return os.path.normpath(path)

    def _reason_enabled(self, reason):
        if reason == REASON_FACE:
            return bool(self.cfg.get("screenshot_on_face", True))
        if reason == REASON_NOFACE:
            return bool(self.cfg.get("screenshot_on_noface", True))
        if reason == REASON_LOCK:
            return bool(self.cfg.get("screenshot_on_lock", True))
        return True

    # ---------------------------------------------------------------- 抓图
    def capture(self, reason=REASON_MANUAL, force=False):
        """抓一张并保存, 返回文件路径; 失败返回 None。

        force=True 时忽略总开关(手动"立即截图"用), 仍遵守各事件自身的开关。
        """
        with self.lock:
            cfg = dict(self.cfg)
            enabled = self.enabled
        if not enabled and not force:
            return None
        if reason == REASON_FACE and not bool(cfg.get("screenshot_on_face", True)):
            return None
        if reason == REASON_NOFACE and not bool(cfg.get("screenshot_on_noface", True)):
            return None
        if reason == REASON_LOCK and not bool(cfg.get("screenshot_on_lock", True)):
            return None

        import cv2

        try:
            desktop = capture_desktop()
        except Exception as exc:
            self.last_error = "抓屏失败: %s" % exc
            logging.warning("截图: %s", self.last_error)
            return None

        cam = None
        if cfg.get("screenshot_camera_overlay", True) and self.get_camera_frame:
            try:
                cam = self.get_camera_frame()
            except Exception as exc:
                logging.debug("截图: 取摄像头画面失败: %s", exc)
                cam = None

        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        img = compose(desktop, cam, reason, stamp)

        rel = str(cfg.get("screenshot_dir", "shots") or "shots")
        directory = os.path.normpath(rel if os.path.isabs(rel) else os.path.join(self.base_dir, rel))
        try:
            os.makedirs(directory, exist_ok=True)
        except Exception as exc:
            self.last_error = "创建目录失败: %s" % exc
            logging.warning("截图: %s", self.last_error)
            return None

        fmt = str(cfg.get("screenshot_format", "jpg") or "jpg").lower()
        if fmt not in ("jpg", "jpeg", "png"):
            fmt = "jpg"
        ext = "png" if fmt == "png" else "jpg"
        base_name = "%s_%s" % (time.strftime("%Y%m%d_%H%M%S"), reason)

        with self._io_lock:
            path = os.path.join(directory, "%s.%s" % (base_name, ext))
            seq = 1
            while os.path.exists(path):
                path = os.path.join(directory, "%s_%02d.%s" % (base_name, seq, ext))
                seq += 1

            try:
                if ext == "png":
                    ok, buf = cv2.imencode(".png", img)
                else:
                    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY),
                                                         int(cfg.get("screenshot_quality", 92))])
                if ok:
                    with open(path, "wb") as f:
                        f.write(buf.tobytes())
            except Exception as exc:
                ok = False
                self.last_error = "保存失败: %s" % exc
            if not ok:
                self.last_error = self.last_error or "保存失败"
                logging.warning("截图: 保存失败: %s", path)
                return None

            self.last_path = path
            self.last_error = ""
            self.last_reason = reason
            self.saved_count += 1
            with self.lock:
                self._count_cache = (0.0, None)
            logging.info("截图已保存(%s): %s", REASON_TEXT.get(reason, reason), path)
            try:
                self.cleanup()
            except Exception as exc:
                logging.warning("截图: 清理旧图失败: %s", exc)
            return path

    # ---------------------------------------------------------------- 清理
    def cleanup(self):
        """按保留天数 + 最多张数清理旧截图, 返回删除数量。"""
        directory = self.get_dir()
        if not os.path.isdir(directory):
            return 0
        days = int(self.cfg.get("screenshot_retention_days", 7) or 0)
        max_files = int(self.cfg.get("screenshot_max_files", 500) or 0)
        exts = ("*.jpg", "*.png", "*.jpeg")
        files = []
        for pat in exts:
            files.extend(glob.glob(os.path.join(directory, pat)))
        if not files:
            return 0

        removed = 0
        keep = []
        now = time.time()
        for path in files:
            try:
                mtime = os.path.getmtime(path)
            except OSError:
                continue
            if days > 0 and (now - mtime) > days * 86400:
                try:
                    os.remove(path)
                    removed += 1
                except OSError:
                    keep.append((mtime, path))
            else:
                keep.append((mtime, path))

        if max_files > 0 and len(keep) > max_files:
            keep.sort(key=lambda x: x[0])
            for _, path in keep[:len(keep) - max_files]:
                try:
                    os.remove(path)
                    removed += 1
                except OSError:
                    pass
        if removed:
            logging.info("截图: 清理旧图 %d 张", removed)
        return removed

    def count_files(self, max_age=5.0):
        """统计目录里的截图数(带 5 秒缓存, 避免托盘每秒扫盘)。"""
        now = time.time()
        with self.lock:
            ts, total = self._count_cache
            if total is not None and (now - ts) < max_age:
                return total
        directory = self.get_dir()
        total = 0
        if os.path.isdir(directory):
            for pat in ("*.jpg", "*.png", "*.jpeg"):
                total += len(glob.glob(os.path.join(directory, pat)))
        with self.lock:
            self._count_cache = (now, total)
        return total

    # ---------------------------------------------------------------- 定时
    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._timer_loop, name="screenshot-timer", daemon=True)
        self.thread.start()
        logging.info("截图定时器已启动")

    def stop(self):
        self.stop_event.set()

    def _timer_loop(self):
        next_at = 0.0
        last_interval = 0.0
        while not self.stop_event.is_set():
            # 每秒醒一次, 便于响应配置热更新与退出
            if self.stop_event.wait(1.0):
                return
            try:
                interval = float(self.cfg.get("screenshot_interval_seconds", 0) or 0)
            except (TypeError, ValueError):
                interval = 0.0
            if interval <= 0 or not self.enabled:
                next_at = 0.0
                last_interval = 0.0
                continue
            now = time.time()
            if not next_at or interval != last_interval:
                next_at = now + interval      # 启动或修改间隔后按新间隔重算
                last_interval = interval
                continue
            if now >= next_at:
                try:
                    self.capture(REASON_TIMER)
                except Exception as exc:
                    logging.warning("定时截图异常: %s", exc)
                next_at = now + interval

    # ---------------------------------------------------------------- 状态
    def status(self):
        return {
            "enabled": self.enabled,
            "dir": self.get_dir(),
            "saved": self.saved_count,
            "files": self.count_files(),
            "last_path": self.last_path,
            "last_error": self.last_error,
            "interval": float(self.cfg.get("screenshot_interval_seconds", 0) or 0),
        }
