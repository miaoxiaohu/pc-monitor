# -*- coding: utf-8 -*-
"""
PC 离开自动锁屏 (PC Monitor / Auto Lock)

功能:
  - 托盘图标常驻, 实时显示监控状态
  - 通过笔记本摄像头检测画面中是否有人脸
  - 连续无人超过设定秒数(默认 10s)后自动锁定 Windows
  - 摄像头无信号 / 环境过暗时不误锁, 只提示
  - 可注册为"登录后自动运行"(当前用户, 不需要管理员权限)

命令行:
  pc_monitor.py                     以托盘方式启动
  pc_monitor.py --selftest          摄像头与人脸检测自检
  pc_monitor.py --install-autostart 注册登录自启
  pc_monitor.py --uninstall-autostart 取消自启
  pc_monitor.py --stop              停止正在运行的实例
"""

import os
import sys
import json
import time
import ctypes
import ctypes.wintypes
import socket
import struct
import hmac
import secrets
import logging
import logging.handlers
import threading
import argparse

from screenshot import (
    ScreenshotManager,
    REASON_FACE,
    REASON_NOFACE,
    REASON_LOCK,
    REASON_MANUAL,
    REASON_TIMER,
)

IS_FROZEN = bool(getattr(sys, "frozen", False))
if IS_FROZEN:
    BASE_DIR = os.path.dirname(os.path.abspath(sys.executable))   # 可写目录(配置/日志)
    RES_DIR = getattr(sys, "_MEIPASS", BASE_DIR)                  # 打包内置资源目录
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    RES_DIR = BASE_DIR
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")
LOG_DIR = os.path.join(BASE_DIR, "logs")
IPC_TOKEN_PATH = os.path.join(LOG_DIR, ".ipc_token")
ICON_DIR = os.path.join(BASE_DIR, "assets")
MODEL_DIR = os.path.join(BASE_DIR, "models")

SINGLE_INSTANCE_PORT = 45771

DEFAULT_CONFIG = {
    "lock_after_seconds": 10.0,      # 连续无人多久后锁定
    "camera_index": 0,                # 摄像头序号
    "frame_width": 640,
    "frame_height": 480,
    "detect_score": 0.6,              # 人脸置信度阈值
    "nms_threshold": 0.3,
    "detect_interval_ms": 150,        # 检测间隔(毫秒)
    "require_eyes_visible": True,     # 需要看到眼睛(正脸)才算人在
    "eye_dist_ratio_min": 0.25,       # 两眼间距/人脸宽度低于此值视为侧脸/低头
    "min_face_width_ratio": 0.06,     # 最小人脸宽度占比(过滤远处路人, 0=关闭)
    "face_confirm_frames": 2,         # 连续检测到人脸的确认帧数(防单帧误检清零倒计时)
    "noface_confirm_seconds": 1.5,    # 有人->无人防抖缓冲秒数(防低头/喝水刷屏通知)
    "detect_max_width": 480,          # 推理前最大宽度(高分辨率降采样降 CPU)
    "min_brightness": 12.0,           # 低于该亮度视为环境太暗, 不锁屏
    "black_threshold": 2.0,           # 低于该亮度视为摄像头无信号
    "black_seconds": 5.0,             # 无信号持续多久后提示
    "startup_grace_seconds": 8.0,     # 启动后宽限期
    "require_idle": True,             # 键鼠活跃免锁(最近 idle_seconds 秒有操作不锁)
    "idle_seconds": 5.0,              # 键鼠静止多少秒后才允许锁屏
    "exempt_fullscreen": True,        # 全屏视频/游戏/PPT演示自动免锁
    "exempt_processes": [             # 会议软件等白名单进程(运行时自动免锁)
        "Zoom.exe", "Teams.exe", "ms-teams.exe",
        "wemeetapp.exe", "DingTalk.exe", "Feishu.exe", "Lark.exe",
    ],
    "lock_warning_overlay": True,     # 锁屏前弹出顶部轻量浮层预警
    "lock_warning_seconds": 3.0,      # 锁屏前几秒弹出浮层
    "notify_on_lock": True,
    "dry_run_lock": False,          # True = 只记录不真的锁屏(调试用)
    "lock_cooldown_seconds": 60.0,  # 锁定后的冷却时间, 避免反复触发
    "model_file": "face_detection_yunet_2023mar.onnx",
    # ---- 截图 ----
    "screenshot_enabled": False,        # 截图总开关
    "screenshot_on_face": True,         # 有人时截图
    "screenshot_on_noface": True,       # 无人时截图
    "screenshot_on_lock": True,         # 锁屏时截图
    "screenshot_interval_seconds": 0,   # 定时截图间隔(秒), 0 = 关闭
    "screenshot_dir": "shots",          # 保存目录(相对程序目录)
    "screenshot_format": "jpg",         # jpg / png
    "screenshot_quality": 92,           # jpg 质量
    "screenshot_camera_overlay": True,  # 把摄像头画面叠加到截图右下角
    "screenshot_retention_days": 7,     # 旧图保留天数
    "screenshot_max_files": 500,        # 最多保留张数
}

STATE_FACE = "face"            # 检测到人
STATE_NO_FACE = "noface"       # 画面正常但没有人
STATE_NO_SIGNAL = "nosignal"   # 摄像头无信号 / 全黑
STATE_DARK = "dark"            # 环境太暗, 无法可靠判断
STATE_PAUSED = "paused"        # 已暂停监控
STATE_EXEMPT = "exempt"        # 全屏/演示/会议自动免锁
STATE_LOCKED = "locked"        # 刚执行了锁屏
STATE_STOPPED = "stopped"      # 未在运行

STATE_TEXT = {
    STATE_FACE: "检测到有人",
    STATE_NO_FACE: "未检测到人",
    STATE_NO_SIGNAL: "摄像头无信号",
    STATE_DARK: "环境过暗",
    STATE_PAUSED: "监控已暂停",
    STATE_EXEMPT: "全屏/会议免锁",
    STATE_LOCKED: "已锁定系统",
    STATE_STOPPED: "监控未运行",
}

STATE_ICON = {
    STATE_FACE: "face",
    STATE_NO_FACE: "noface",
    STATE_NO_SIGNAL: "nosignal",
    STATE_DARK: "dark",
    STATE_PAUSED: "paused",
    STATE_EXEMPT: "paused",
    STATE_LOCKED: "locked",
    STATE_STOPPED: "face",
}

_APP = None   # 全局引用, 供停止指令调用


def resolve_model_path(model_file):
    """模型优先用 exe 同目录下的(用户可替换), 否则用打包内置的那份。"""
    local = os.path.join(MODEL_DIR, model_file)
    if os.path.isfile(local):
        return local
    bundled = os.path.join(RES_DIR, "models", model_file)
    if os.path.isfile(bundled):
        try:
            os.makedirs(MODEL_DIR, exist_ok=True)
            import shutil
            shutil.copyfile(bundled, local)
            logging.info("已释放人脸检测模型到 %s", local)
        except Exception as exc:
            logging.warning("释放模型失败(使用内置只读副本): %s", exc)
        return local if os.path.isfile(local) else bundled
    return local


def ensure_config_file():
    """首次运行时生成一份默认配置。"""
    if not os.path.isfile(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(DEFAULT_CONFIG, f, indent=2, ensure_ascii=False)
            logging.info("已生成默认配置: %s", CONFIG_PATH)
        except Exception as exc:
            logging.warning("生成默认配置失败: %s", exc)


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    if os.path.isfile(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8-sig") as f:
                cfg.update(json.load(f))
        except Exception as exc:
            logging.warning("配置文件读取失败, 使用默认配置: %s", exc)
    return cfg


def safe_print(*args):
    """pythonw.exe 下 sys.stdout 为 None, print 会直接抛异常。"""
    try:
        if sys.stdout is not None:
            print(*args)
    except Exception:
        pass


def setup_logging():
    os.makedirs(LOG_DIR, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")
    fh = logging.handlers.RotatingFileHandler(
        os.path.join(LOG_DIR, "pc_monitor.log"), maxBytes=512 * 1024, backupCount=3, encoding="utf-8"
    )
    fh.setFormatter(fmt)
    root.addHandler(fh)
    if sys.stdout is not None:
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        root.addHandler(sh)
    return root


# ---------------------------------------------------------------- 系统工具
def lock_workstation():
    """锁定当前 Windows 会话。返回 True 表示成功发出锁定指令。"""
    try:
        return bool(ctypes.windll.user32.LockWorkStation())
    except Exception as exc:
        logging.error("锁定失败: %s", exc)
        return False


def is_workstation_locked():
    """检测当前 Windows 会话是否已处于锁屏状态。"""
    try:
        DESKTOP_SWITCHDESKTOP = 0x0100
        hdesk = ctypes.windll.user32.OpenInputDesktop(0, False, DESKTOP_SWITCHDESKTOP)
        if not hdesk:
            return True
        ctypes.windll.user32.CloseDesktop(hdesk)
        return False
    except Exception:
        return False


def is_fullscreen_or_presentation():
    """检测当前是否处于全屏应用/游戏/PPT 演示状态(SHQueryUserNotificationState)。"""
    try:
        state = ctypes.c_int(0)
        hr = ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state))
        # QUNS_BUSY=2, QUNS_RUNNING_D3D_FULL_SCREEN=3, QUNS_PRESENTATION_MODE=4
        return hr == 0 and state.value in (2, 3, 4)
    except Exception:
        return False


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.wintypes.DWORD),
        ("cntUsage", ctypes.wintypes.DWORD),
        ("th32ProcessID", ctypes.wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_void_p),
        ("th32ModuleID", ctypes.wintypes.DWORD),
        ("cntThreads", ctypes.wintypes.DWORD),
        ("th32ParentProcessID", ctypes.wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", ctypes.wintypes.DWORD),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


def has_exempt_process(target_names):
    """零依赖枚举 Windows 进程列表, 判断白名单进程是否正在运行。"""
    if not target_names:
        return False
    targets = {str(n).strip().lower() for n in target_names if str(n).strip()}
    if not targets:
        return False
    TH32CS_SNAPPROCESS = 0x00000002
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateToolhelp32Snapshot.restype = ctypes.wintypes.HANDLE
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == INVALID_HANDLE_VALUE:
        return False
    try:
        pe = _PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        if not kernel32.Process32FirstW(snap, ctypes.byref(pe)):
            return False
        while True:
            if pe.szExeFile.lower() in targets:
                return True
            if not kernel32.Process32NextW(snap, ctypes.byref(pe)):
                break
        return False
    except Exception:
        return False
    finally:
        try:
            kernel32.CloseHandle(snap)
        except Exception:
            pass


def _create_face_detector(cv2, model_path, size, score, nms):
    """加载 YuNet 模型: 优先用内存 buffer 加载, 彻底兼容 Windows 中文路径。"""
    try:
        with open(model_path, "rb") as f:
            buf = f.read()
        return cv2.FaceDetectorYN.create("onnx", buf, b"", size, score, nms, 5000)
    except Exception:
        return cv2.FaceDetectorYN.create(model_path, "", size, score, nms, 5000)


def _imwrite_unicode(path, img, params=None):
    """兼容 Windows 中文路径的图片保存。"""
    import cv2
    ext = os.path.splitext(path)[1] or ".jpg"
    ok, buf = cv2.imencode(ext, img, params or [])
    if not ok:
        return False
    with open(path, "wb") as f:
        f.write(buf.tobytes())
    return True


def idle_seconds():
    """键盘/鼠标空闲时间(秒), 失败返回 0。"""
    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.wintypes.UINT), ("dwTime", ctypes.wintypes.DWORD)]

    lii = LASTINPUTINFO()
    lii.cbSize = ctypes.sizeof(LASTINPUTINFO)
    if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):
        tick = ctypes.windll.kernel32.GetTickCount()
        return ((tick - lii.dwTime) & 0xFFFFFFFF) / 1000.0
    return 0.0


def pythonw_path():
    """当前解释器对应的 pythonw.exe, 用于无窗口自启。"""
    cand = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return cand if os.path.isfile(cand) else sys.executable


AUTOSTART_NAME = "PCMonitorAutoLock"
AUTOSTART_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def autostart_command():
    if IS_FROZEN:
        return '"%s"' % sys.executable
    return '"%s" "%s"' % (pythonw_path(), os.path.abspath(__file__))


def is_autostart_enabled():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_KEY) as key:
            winreg.QueryValueEx(key, AUTOSTART_NAME)
            return True
    except Exception:
        return False


def set_autostart(enabled):
    import winreg
    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER, AUTOSTART_KEY, 0, winreg.KEY_SET_VALUE
    ) as key:
        if enabled:
            winreg.SetValueEx(key, AUTOSTART_NAME, 0, winreg.REG_SZ, autostart_command())
            logging.info("已注册登录自启: %s", autostart_command())
        else:
            try:
                winreg.DeleteValue(key, AUTOSTART_NAME)
                logging.info("已取消登录自启")
            except FileNotFoundError:
                pass


# ---------------------------------------------------------------- 摄像头检测
class FaceMonitor(object):
    """后台线程: 持续抓帧做人脸检测, 维护状态与最后看到人的时间。"""

    def __init__(self, cfg):
        self.cfg = cfg
        self.lock = threading.Lock()
        self.state = STATE_STOPPED
        self.start_ts = time.time()
        self.last_face_ts = time.time()   # 从启动开始计时, 否则从未见到人脸时永不锁定
        self.black_since = 0.0
        self.paused_until = 0.0
        self.last_error = ""
        self.detector = None
        self.thread = None
        self.stop_event = threading.Event()
        self.frame_count = 0
        self.face_count = 0
        self.lock_count = 0
        self.last_lock_ts = 0.0
        self.fps = 0.0
        self._fps_mark = (0, time.time())
        self.dry_run = bool(cfg.get("dry_run_lock", False))
        self._pending_cfg = None
        self.cap = None
        self.last_frame = None
        self.last_brightness = 0.0
        self.screenshot = None   # ScreenshotManager, 由主程序注入
        self._overlay_proc = None
        self._exempt_cache = (0.0, False)

    def _is_exempt(self, now):
        """判断是否处于全屏/演示/白名单会议软件免锁状态(带 2 秒缓存)。"""
        ts, cached = self._exempt_cache
        if now - ts < 2.0:
            return cached
        exempt = False
        if self.cfg.get("exempt_fullscreen", True) and is_fullscreen_or_presentation():
            exempt = True
        elif has_exempt_process(self.cfg.get("exempt_processes")):
            exempt = True
        self._exempt_cache = (now, exempt)
        return exempt

    def _show_overlay(self, remain_sec):
        """在锁屏前最后几秒弹出顶部轻量倒计时浮层(独立进程, 不抢焦点)。"""
        if not self.cfg.get("lock_warning_overlay", True):
            return
        if self._overlay_proc is not None and self._overlay_proc.poll() is None:
            return
        import subprocess
        sec_str = "%.1f" % max(1.0, remain_sec)
        if IS_FROZEN:
            cmd = [sys.executable, "--overlay", sec_str]
        else:
            script = os.path.join(BASE_DIR, "overlay.py")
            if not os.path.isfile(script):
                return
            cmd = [pythonw_path(), script, sec_str]
        if self.dry_run:
            cmd.append("--dry-run")
        try:
            self._overlay_proc = subprocess.Popen(
                cmd, cwd=BASE_DIR,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
            )
        except Exception as exc:
            logging.debug("启动锁屏预警浮层失败: %s", exc)

    def _close_overlay(self):
        proc = self._overlay_proc
        self._overlay_proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass

    def update_config(self, cfg):
        """请求在检测线程里应用新配置(线程安全)。"""
        with self.lock:
            self._pending_cfg = dict(cfg)
        logging.info("收到配置更新请求")

    def _apply_config(self, cfg):
        import cv2
        old = self.cfg
        need_detector = (cfg.get("detect_score") != old.get("detect_score")
                         or cfg.get("nms_threshold") != old.get("nms_threshold"))
        need_camera = (cfg.get("camera_index") != old.get("camera_index")
                       or cfg.get("frame_width") != old.get("frame_width")
                       or cfg.get("frame_height") != old.get("frame_height"))
        self.cfg = dict(cfg)
        self.dry_run = bool(cfg.get("dry_run_lock", False))
        if self.screenshot is not None:
            try:
                self.screenshot.update_config(cfg)
            except Exception as exc:
                logging.warning("同步截图配置失败: %s", exc)
        if need_detector:
            try:
                self.detector = self._load_detector()
                logging.info("配置已更新: 重建人脸检测器")
            except Exception as exc:
                logging.error("重建检测器失败: %s", exc)
        if need_camera:
            try:
                old_cap = self.cap
                self.cap = self._open_camera(cv2)
                try:
                    if old_cap is not None:
                        old_cap.release()
                except Exception:
                    pass
                logging.info("配置已更新: 已重开摄像头")
            except Exception as exc:
                logging.error("重开摄像头失败: %s", exc)
        logging.info("配置已热更新")

    def get_last_frame(self):
        """取最近一帧原始画面, 供设置面板的摄像头自检使用。"""
        with self.lock:
            return None if self.last_frame is None else self.last_frame.copy()

    def snapshot(self):
        with self.lock:
            state = self.state
            remain = max(0.0, self.paused_until - time.time()) if state == STATE_PAUSED else 0.0
            elapsed = 0.0
            if state == STATE_NO_FACE and self.last_face_ts:
                elapsed = max(0.0, time.time() - self.last_face_ts)
            return {
                "state": state,
                "elapsed": elapsed,
                "paused_remain": remain,
                "error": self.last_error,
                "brightness": self.last_brightness,
                "frames": self.frame_count,
                "faces": self.face_count,
                "fps": self.fps,
            }

    def set_state(self, state):
        with self.lock:
            self.state = state

    def _shot(self, reason):
        """事件触发截图(失败不影响主流程)。"""
        mgr = self.screenshot
        if mgr is None:
            return
        try:
            mgr.capture(reason)
        except Exception as exc:
            logging.warning("截图异常(%s): %s", reason, exc)

    def pause(self, minutes=10):
        with self.lock:
            self.paused_until = time.time() + minutes * 60
            self.state = STATE_PAUSED
        logging.info("暂停监控 %s 分钟", minutes)

    def resume(self):
        with self.lock:
            self.paused_until = 0.0
            self.state = STATE_NO_FACE
            self.last_face_ts = time.time()
        logging.info("恢复监控")

    def mark_locked(self):
        """手动锁屏后同步状态, 避免后台线程重复触发锁屏与截图。"""
        now = time.time()
        with self.lock:
            self.last_face_ts = now
            self.last_lock_ts = now
            self.state = STATE_LOCKED

    def _eyes_visible(self, det_row):
        """检查该人脸的关键点是否表明眼睛可见(正脸朝向摄像头)。

        YuNet 每行输出 15 个值:
          [x, y, w, h, re_x, re_y, le_x, le_y, nose_x, nose_y,
           rm_x, rm_y, lm_x, lm_y, score]
        右眼(re)、左眼(le)、鼻尖(nose)、右嘴角(rm)、左嘴角(lm)。
        通过两眼间距与人脸宽度的比值判断是否正脸: 侧脸/低头时该比值会很小。
        """
        fx, fy, fw, fh = det_row[0:4]
        re_x, re_y = det_row[4], det_row[5]   # 右眼
        le_x, le_y = det_row[6], det_row[7]   # 左眼
        if fw < 1 or fh < 1:
            return False
        # 两眼水平间距与人脸宽度之比
        eye_dist = abs(le_x - re_x)
        ratio = eye_dist / fw
        if ratio < self.cfg.get("eye_dist_ratio_min", 0.25):
            return False
        # 两眼应落在人脸框内(留 10% 边距)
        margin = fw * 0.1
        if not (fx + margin <= re_x <= fx + fw - margin):
            return False
        if not (fx + margin <= le_x <= fx + fw - margin):
            return False
        # 两眼高度差不超过人脸高度的 30%(排除歪头过大)
        if abs(le_y - re_y) > fh * 0.3:
            return False
        return True

    def _has_visible_face(self, det, frame_w=0):
        """检测结果中是否存在至少一张满足最小尺寸且"眼睛可见"的正脸。

        require_eyes_visible=False 时仅检查最小人脸尺寸(若配置)。
        """
        if det is None or len(det) == 0:
            return False
        min_ratio = float(self.cfg.get("min_face_width_ratio", 0.06) or 0.0)
        require_eyes = bool(self.cfg.get("require_eyes_visible", True))
        for row in det:
            try:
                fw = float(row[2])
                if frame_w > 0 and min_ratio > 0.0 and (fw / float(frame_w)) < min_ratio:
                    continue
                if not require_eyes or self._eyes_visible(row):
                    return True
            except Exception:
                continue
        return False

    @staticmethod
    def _enhance_clahe(cv2, bgr):
        """对亮度通道做 CLAHE 局部对比度增强, 改善暗光与强逆光人脸召回。"""
        ycrcb = cv2.cvtColor(bgr, cv2.COLOR_BGR2YCrCb)
        y, cr, cb = cv2.split(ycrcb)
        clahe = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8))
        y = clahe.apply(y)
        return cv2.cvtColor(cv2.merge((y, cr, cb)), cv2.COLOR_YCrCb2BGR)

    def _detect_frame(self, cv2, detector, frame, brightness, try_clahe_fallback=False):
        """降采样 + 自适应 CLAHE 增强后执行人脸检测, 返回 (det, has_valid_face)。"""
        h, w = frame.shape[:2]
        max_w = int(self.cfg.get("detect_max_width", 480) or 0)
        if max_w > 0 and w > max_w:
            scale = max_w / float(w)
            dw, dh = max_w, max(1, int(h * scale))
            work = cv2.resize(frame, (dw, dh), interpolation=cv2.INTER_AREA)
        else:
            work = frame
            dw, dh = w, h

        detector.setInputSize((dw, dh))
        if brightness < 60.0:
            enhanced = self._enhance_clahe(cv2, work)
            _, det = detector.detect(enhanced)
            return det, self._has_visible_face(det, frame_w=dw)

        _, det = detector.detect(work)
        if self._has_visible_face(det, frame_w=dw):
            return det, True
        if try_clahe_fallback:
            enhanced = self._enhance_clahe(cv2, work)
            _, det2 = detector.detect(enhanced)
            if self._has_visible_face(det2, frame_w=dw):
                return det2, True
        return det, False

    def _load_detector(self):
        import cv2
        model = resolve_model_path(self.cfg["model_file"])
        if not os.path.isfile(model):
            raise RuntimeError("缺少人脸检测模型: %s" % model)
        return _create_face_detector(
            cv2, model, (self.cfg["frame_width"], self.cfg["frame_height"]),
            self.cfg["detect_score"], self.cfg["nms_threshold"],
        )

    def _open_camera(self, cv2):
        last_err = ""
        for backend, name in ((cv2.CAP_DSHOW, "DSHOW"), (cv2.CAP_MSMF, "MSMF"), (cv2.CAP_ANY, "ANY")):
            try:
                cap = cv2.VideoCapture(self.cfg["camera_index"], backend)
                if cap.isOpened():
                    cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.cfg["frame_width"])
                    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.cfg["frame_height"])
                    logging.info("摄像头打开成功(index=%s, backend=%s)", self.cfg["camera_index"], name)
                    return cap
                cap.release()
                last_err = "%s 后端无法打开" % name
            except Exception as exc:
                last_err = "%s: %s" % (name, exc)
        raise RuntimeError("无法打开摄像头 %s (%s)" % (self.cfg["camera_index"], last_err))

    def run(self):
        import cv2
        try:
            self.detector = self._load_detector()
        except Exception as exc:
            logging.error("人脸检测初始化失败: %s", exc)
            with self.lock:
                self.state = STATE_NO_SIGNAL
                self.last_error = str(exc)
            return

        cap = None
        last_detect = 0.0
        has_face = False
        face_streak = 0
        noface_since = 0.0
        prev_loop_ts = time.time()
        with self.lock:
            self.start_ts = prev_loop_ts
            self.last_face_ts = prev_loop_ts
        frame = None
        try:
            while not self.stop_event.is_set():
                with self.lock:
                    pending = self._pending_cfg
                    self._pending_cfg = None
                if pending:
                    self._apply_config(pending)
                    cap = self.cap

                # 系统已处于锁屏状态时主动释放摄像头(熄灭指示灯、不与 Windows Hello 冲突)
                if not self.dry_run and is_workstation_locked():
                    self._close_overlay()
                    if cap is not None:
                        try:
                            cap.release()
                        except Exception:
                            pass
                        cap = None
                        self.cap = None
                        logging.info("系统已锁屏, 暂时释放摄像头")
                    now_locked = time.time()
                    with self.lock:
                        self.state = STATE_LOCKED
                        self.last_face_ts = now_locked
                        self.last_frame = None
                    has_face = False
                    face_streak = 0
                    noface_since = 0.0
                    self.black_since = 0.0
                    self.stop_event.wait(1.0)
                    prev_loop_ts = time.time()
                    continue

                if cap is None:
                    try:
                        cap = self._open_camera(cv2)
                        self.cap = cap
                        with self.lock:
                            self.last_error = ""
                    except Exception as exc:
                        logging.error("%s", exc)
                        with self.lock:
                            self.state = STATE_NO_SIGNAL
                            self.last_error = str(exc)
                            self.last_face_ts = time.time()
                        self.stop_event.wait(3.0)
                        prev_loop_ts = time.time()
                        continue
                ok, frame = cap.read()
                if not ok or frame is None:
                    self.stop_event.wait(0.2)
                    try:
                        cap.release()
                    except Exception:
                        pass
                    cap = None
                    self.cap = None
                    try:
                        cap = self._open_camera(cv2)
                        self.cap = cap
                    except Exception as exc:
                        logging.error("摄像头重连失败: %s", exc)
                        with self.lock:
                            self.state = STATE_NO_SIGNAL
                            self.last_error = str(exc)
                            self.last_face_ts = time.time()
                        self.stop_event.wait(3.0)
                        prev_loop_ts = time.time()
                    continue

                now = time.time()
                # 检测休眠/睡眠唤醒或系统时间跳变, 重置计时避免唤醒瞬间误锁
                if now - prev_loop_ts > 5.0 or now < prev_loop_ts - 5.0:
                    logging.info("检测到时间跳变(%.1fs, 可能刚休眠唤醒), 重置离开计时", now - prev_loop_ts)
                    with self.lock:
                        self.last_face_ts = now
                    face_streak = 0
                    noface_since = 0.0
                    self.black_since = 0.0
                prev_loop_ts = now
                self.frame_count += 1
                with self.lock:
                    self.last_frame = frame
                mark_frames, mark_ts = self._fps_mark
                if now - mark_ts >= 2.0:
                    self.fps = (self.frame_count - mark_frames) / (now - mark_ts)
                    self._fps_mark = (self.frame_count, now)
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                brightness = float(gray.mean())
                with self.lock:
                    self.last_brightness = brightness

                # 全黑 -> 摄像头无信号 / 物理遮挡 / 待机中摄像头被关闭
                if brightness < self.cfg["black_threshold"]:
                    if not self.black_since:
                        self.black_since = now
                    if now - self.black_since >= self.cfg["black_seconds"]:
                        with self.lock:
                            self.state = STATE_NO_SIGNAL
                            self.last_error = "画面全黑, 摄像头可能被遮挡或未授权"
                            self.last_face_ts = now  # 冻结倒计时, 恢复后不瞬间锁屏
                        has_face = False
                        face_streak = 0
                        noface_since = 0.0
                    time.sleep(0.1)
                    continue
                else:
                    self.black_since = 0.0

                # 定时检测, 控制开销
                if (now - last_detect) * 1000.0 >= self.cfg["detect_interval_ms"]:
                    last_detect = now
                    _, raw_face = self._detect_frame(
                        cv2, self.detector, frame, brightness, try_clahe_fallback=has_face
                    )
                    if raw_face:
                        self.face_count += 1
                        face_streak += 1
                        noface_since = 0.0
                        confirm = max(1, int(self.cfg.get("face_confirm_frames", 2) or 1))
                        if has_face or face_streak >= confirm:
                            has_face = True
                    else:
                        face_streak = 0
                        if has_face:
                            if not noface_since:
                                noface_since = now
                            debounce = max(0.0, float(self.cfg.get("noface_confirm_seconds", 1.5) or 0.0))
                            if now - noface_since >= debounce:
                                has_face = False
                                with self.lock:
                                    self.last_face_ts = noface_since
                                noface_since = 0.0

                # ---- 状态机 ----
                with self.lock:
                    paused = self.paused_until > now
                    if paused:
                        self.state = STATE_PAUSED
                        self.last_face_ts = now  # 暂停期间冻结倒计时, 到期后重新计时
                if paused:
                    self._close_overlay()
                    face_streak = 0
                    noface_since = 0.0
                    time.sleep(0.2)
                    continue

                if self._is_exempt(now):
                    self._close_overlay()
                    with self.lock:
                        self.state = STATE_EXEMPT
                        self.last_face_ts = now
                    face_streak = 0
                    noface_since = 0.0
                    time.sleep(0.3)
                    continue

                if has_face:
                    self._close_overlay()
                    with self.lock:
                        prev_state = self.state
                        if prev_state != STATE_FACE:
                            logging.info("状态: 检测到有人")
                        # 仅在真正看到脸(非丢失防抖期内)时刷新最后见人时间
                        if not noface_since:
                            self.last_face_ts = now
                        self.state = STATE_FACE
                    if prev_state != STATE_FACE:
                        self._shot(REASON_FACE)
                    continue

                # 没有检测到人
                if brightness < self.cfg["min_brightness"]:
                    self._close_overlay()
                    with self.lock:
                        self.state = STATE_DARK
                        self.last_face_ts = now  # 冻结倒计时, 恢复明亮后不瞬间锁屏
                    face_streak = 0
                    noface_since = 0.0
                    time.sleep(0.2)
                    continue

                locked_still = False
                in_cooldown = False
                with self.lock:
                    prev_state = self.state
                    if self.state == STATE_LOCKED:
                        if not self.dry_run and is_workstation_locked():
                            # 系统仍处于锁屏界面, 保持已锁状态, 避免反复触发锁屏与截图
                            self.last_face_ts = now
                            locked_still = True
                        elif now - self.last_lock_ts < self.cfg.get("lock_cooldown_seconds", 60.0):
                            in_cooldown = True
                        else:
                            logging.info("状态: 未检测到人")
                            self.state = STATE_NO_FACE
                    else:
                        if self.state != STATE_NO_FACE:
                            logging.info("状态: 未检测到人")
                        self.state = STATE_NO_FACE
                if locked_still:
                    time.sleep(0.5)
                    continue
                if in_cooldown:
                    time.sleep(0.2)
                    continue
                if prev_state != STATE_NO_FACE and prev_state != STATE_LOCKED:
                    self._shot(REASON_NOFACE)

                if now - self.start_ts < self.cfg["startup_grace_seconds"]:
                    time.sleep(0.2)
                    continue

                elapsed = now - (self.last_face_ts or now)

                if self.cfg["require_idle"] and idle_seconds() < self.cfg["idle_seconds"]:
                    self._close_overlay()
                    time.sleep(0.2)
                    continue

                remain = self.cfg["lock_after_seconds"] - elapsed
                warn_sec = float(self.cfg.get("lock_warning_seconds", 3.0) or 0.0)
                if 0 < remain <= warn_sec and (
                        now - self.last_lock_ts >= self.cfg.get("lock_cooldown_seconds", 60.0)):
                    self._show_overlay(remain)

                if elapsed >= self.cfg["lock_after_seconds"] and (
                        now - self.last_lock_ts >= self.cfg.get("lock_cooldown_seconds", 60.0)):
                    self._close_overlay()
                    if not self.dry_run and is_workstation_locked():
                        # 用户已手动锁屏(如 Win+L), 直接同步为已锁状态, 不重复截黑图/锁屏
                        with self.lock:
                            self.last_face_ts = now
                            self.last_lock_ts = now
                            self.state = STATE_LOCKED
                        time.sleep(0.5)
                        continue
                    # 先截图再锁屏: 锁屏后桌面被安全界面接管, 就截不到桌面了
                    self._shot(REASON_LOCK)
                    if self.dry_run:
                        logging.warning("连续无人 %.1f 秒, [安全模式] 未真正锁屏", elapsed)
                        ok = True
                    else:
                        logging.warning("连续无人 %.1f 秒, 执行锁定", elapsed)
                        ok = lock_workstation()
                        if ok:
                            logging.info("已锁定系统")
                        else:
                            logging.error("LockWorkStation 返回失败")
                    with self.lock:
                        self.last_face_ts = time.time()
                        self.last_lock_ts = now
                        self.lock_count += 1
                        self.state = STATE_LOCKED
                    time.sleep(2.0)
        finally:
            self._close_overlay()
            try:
                if self.cap is not None:
                    self.cap.release()
            except Exception:
                pass
            logging.info("检测线程退出")


# ---------------------------------------------------------------- 托盘界面
class TrayApp(object):
    def __init__(self, cfg, monitor):
        import pystray
        from icon_gen import build_icons

        self.cfg = cfg
        self.monitor = monitor
        self.pystray = pystray
        self.icons = build_icons(ICON_DIR)
        self.icon = pystray.Icon(
            "pc_monitor",
            icon=self.icons["face"],
            title="PC 离开自动锁屏",
            menu=self._build_menu(),
        )
        self._last_state = None
        self._last_title = ""
        self._cfg_mtime = self._read_cfg_mtime()

    @staticmethod
    def _read_cfg_mtime():
        try:
            return os.path.getmtime(CONFIG_PATH)
        except OSError:
            return None

    def _status_text(self):
        snap = self.monitor.snapshot()
        state = snap["state"]
        text = STATE_TEXT.get(state, state)
        if state == STATE_NO_FACE:
            remain = max(0.0, self.cfg["lock_after_seconds"] - snap["elapsed"])
            text = "%s, %.0f 秒后锁定" % (text, remain)
        elif state == STATE_PAUSED:
            text = "%s, 剩余 %.1f 分钟" % (text, snap["paused_remain"] / 60.0)
        elif state == STATE_NO_SIGNAL and snap["error"]:
            text = "%s (%s)" % (text, snap["error"])
        text = "%s | 亮度 %.1f | %.0f fps" % (text, snap["brightness"], snap["fps"])
        mgr = getattr(self.monitor, "screenshot", None)
        if mgr is not None and mgr.enabled:
            text = "%s | 截图 %d 张" % (text, mgr.count_files())
        return text

    def _build_menu(self):
        Item = self.pystray.MenuItem
        return self.pystray.Menu(
            Item(lambda item: self._status_text(), None, enabled=False),
            self.pystray.Menu.SEPARATOR,
            Item("立即锁定屏幕", self._on_lock_now),
            Item("摄像头自检（保存快照）", self._on_selftest),
            Item("立即截图", self._on_screenshot),
            Item("打开截图目录", self._on_open_shots),
            Item("设置…", self._on_settings, default=True),
            Item("安全模式（不真的锁屏）", self._on_toggle_dry_run,
                 checked=lambda item: self.monitor.dry_run),
            Item("暂停监控 10 分钟", self._on_pause,
                 enabled=lambda item: self.monitor.snapshot()["state"] != STATE_PAUSED),
            Item("恢复监控", self._on_resume,
                 enabled=lambda item: self.monitor.snapshot()["state"] == STATE_PAUSED),
            self.pystray.Menu.SEPARATOR,
            Item("开机自动运行", self._on_toggle_autostart, checked=lambda item: is_autostart_enabled()),
            Item("打开日志目录", self._on_open_logs),
            Item("打开程序目录", self._on_open_dir),
            self.pystray.Menu.SEPARATOR,
            Item("退出", self._on_quit),
        )

    def _on_lock_now(self, icon=None, item=None):
        logging.info("菜单触发: 立即锁定")
        if lock_workstation():
            self.monitor.mark_locked()

    def _on_selftest(self, icon=None, item=None):
        threading.Thread(target=self._run_selftest, name="selftest", daemon=True).start()

    def _run_selftest(self):
        def cb(text):
            self._notify(text)
        try:
            selftest(self.cfg, on_result=cb)
        except Exception as exc:
            logging.error("自检异常: %s", exc)
            self._notify("自检异常: %s" % exc)

    def _on_toggle_dry_run(self, icon=None, item=None):
        self.monitor.dry_run = not self.monitor.dry_run
        self.cfg["dry_run_lock"] = self.monitor.dry_run
        logging.info("安全模式: %s", "开启" if self.monitor.dry_run else "关闭")
        if self.monitor.dry_run:
            self._notify("安全模式已开启（仅提示不锁屏）")
        else:
            self._notify("安全模式已关闭（将正常自动锁屏）")
        try:
            self.icon.update_menu()
        except Exception:
            pass

    def _on_screenshot(self, icon=None, item=None):
        """手动截一张(多显示器 + 摄像头叠加), 后台线程执行避免卡住菜单。"""
        threading.Thread(target=self._run_screenshot, name="shot-manual", daemon=True).start()

    def _run_screenshot(self):
        mgr = getattr(self.monitor, "screenshot", None)
        if mgr is None:
            self._notify("截图功能未初始化")
            return
        try:
            path = mgr.capture(REASON_MANUAL, force=True)
        except Exception as exc:
            logging.error("手动截图异常: %s", exc)
            self._notify("截图失败: %s" % exc)
            return
        if path:
            self._notify("已保存截图: %s" % os.path.basename(path))
        else:
            self._notify(mgr.last_error or "截图失败")

    def _on_open_shots(self, icon=None, item=None):
        mgr = getattr(self.monitor, "screenshot", None)
        directory = mgr.get_dir() if mgr is not None else os.path.join(BASE_DIR, "shots")
        try:
            os.makedirs(directory, exist_ok=True)
            os.startfile(directory)
        except Exception as exc:
            logging.error("打开截图目录失败: %s", exc)
            self._notify("打开截图目录失败: %s" % exc)

    def _on_settings(self, icon=None, item=None):
        """设置面板用独立进程打开, 避免与托盘的消息循环冲突。"""
        import subprocess
        if IS_FROZEN:
            cmd = [sys.executable, "--settings"]
        else:
            script = os.path.join(BASE_DIR, "settings_ui.py")
            if not os.path.isfile(script):
                self._notify("未找到设置面板: %s" % script)
                return
            cmd = [pythonw_path(), script]
        try:
            subprocess.Popen(cmd, cwd=BASE_DIR,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW",
                                                   0x08000000))
            logging.info("已打开设置面板")
        except Exception as exc:
            logging.error("启动设置面板失败: %s", exc)
            self._notify("设置面板启动失败: %s" % exc)

    def _on_pause(self, icon=None, item=None):
        self.monitor.pause(10)
        try:
            self.icon.update_menu()
        except Exception:
            pass

    def _on_resume(self, icon=None, item=None):
        self.monitor.resume()
        try:
            self.icon.update_menu()
        except Exception:
            pass

    def _on_toggle_autostart(self, icon=None, item=None):
        enable = not is_autostart_enabled()
        try:
            set_autostart(enable)
        except Exception as exc:
            logging.error("设置自启失败: %s", exc)
            self._notify("设置开机自启失败: %s" % exc)
            return
        self._notify("开机自动运行已%s" % ("开启" if enable else "关闭"))
        try:
            self.icon.update_menu()
        except Exception:
            pass

    def _on_open_logs(self, icon=None, item=None):
        os.startfile(LOG_DIR)

    def _on_open_dir(self, icon=None, item=None):
        os.startfile(BASE_DIR)

    def _on_quit(self, icon=None, item=None):
        logging.info("用户退出")
        self.monitor.stop_event.set()
        try:
            self.icon.stop()
        except Exception:
            pass

    def reload_config(self):
        """重新读取 config.json 并热应用到检测线程。"""
        self._cfg_mtime = self._read_cfg_mtime()
        cfg = load_config()
        self.cfg = cfg
        self.monitor.update_config(cfg)
        try:
            self.icon.update_menu()
        except Exception:
            pass

    def check_config_reload(self):
        """轮询 config.json 修改时间, 避免与 RELOAD IPC 重复触发。"""
        mtime = self._read_cfg_mtime()
        if mtime is None:
            return
        if self._cfg_mtime is None:
            self._cfg_mtime = mtime
        elif mtime != self._cfg_mtime:
            self.reload_config()

    def _notify(self, message, title="PC 离开自动锁屏"):
        try:
            self.icon.notify(message, title)
        except Exception as exc:
            logging.warning("通知失败: %s", exc)

    def refresh(self):
        snap = self.monitor.snapshot()
        state = snap["state"]
        if state != self._last_state:
            self._last_state = state
            try:
                self.icon.icon = self.icons[STATE_ICON.get(state, "face")]
                self.icon.update_menu()
            except Exception:
                pass
            if state == STATE_NO_SIGNAL:
                self._notify("摄像头无信号, 已暂停自动锁定")
            elif state == STATE_NO_FACE and self.cfg.get("notify_on_lock", True):
                self._notify("未检测到人, %.0f 秒后将自动锁定" % self.cfg["lock_after_seconds"])
            elif state == STATE_LOCKED and self.monitor.dry_run and self.cfg.get("notify_on_lock", True):
                self._notify("[安全模式] 连续无人, 已触发模拟锁屏(未真正锁定)")
        # Windows 托盘 szTip 上限 127 字符, 超长会报错; 仅文本变化时更新
        title = "PC 离开自动锁屏 - %s" % self._status_text()
        if len(title) > 120:
            title = title[:117] + "..."
        if title != self._last_title:
            self._last_title = title
            try:
                self.icon.title = title
            except Exception:
                pass

    def _on_setup(self, icon):
        icon.visible = True

        def ticker():
            while not self.monitor.stop_event.wait(1.0):
                try:
                    self.refresh()
                except Exception as exc:
                    logging.warning("刷新托盘状态失败: %s", exc)
                try:
                    self.check_config_reload()
                except Exception:
                    pass

        threading.Thread(target=ticker, name="tray-refresh", daemon=True).start()

    def run(self):
        self.icon.run(setup=self._on_setup)


# ---------------------------------------------------------------- 单实例 / 停止
def _read_ipc_token():
    try:
        with open(IPC_TOKEN_PATH, "r", encoding="ascii") as f:
            return f.read().strip()
    except OSError:
        return ""


def _build_ipc_payload(cmd):
    tok = _read_ipc_token()
    if tok:
        return ("AUTH %s %s\n" % (tok, cmd.strip())).encode("ascii")
    return (cmd.strip() + "\n").encode("ascii")


def send_stop():
    try:
        s = socket.create_connection(("127.0.0.1", SINGLE_INSTANCE_PORT), timeout=3)
        s.sendall(_build_ipc_payload("QUIT"))
        s.close()
        safe_print("已发送退出指令")
        return True
    except OSError:
        safe_print("没有正在运行的实例")
        return False


def send_command(cmd, timeout=3):
    """向正在运行的实例发送一条命令(QUIT / RELOAD)。"""
    try:
        s = socket.create_connection(("127.0.0.1", SINGLE_INSTANCE_PORT), timeout=timeout)
        s.sendall(_build_ipc_payload(cmd))
        s.close()
        return True
    except OSError:
        return False


def request_frame_from_instance(timeout=5.0):
    """向运行中的主实例索取一帧实时画面(JPEG 字节), 主实例未运行则返回 None。"""
    try:
        s = socket.create_connection(("127.0.0.1", SINGLE_INSTANCE_PORT), timeout=timeout)
    except OSError:
        return None
    try:
        s.sendall(_build_ipc_payload("FRAME"))
        head = b""
        while len(head) < 4:
            chunk = s.recv(4 - len(head))
            if not chunk:
                return None
            head += chunk
        size = struct.unpack(">I", head)[0]
        if size == 0:
            return None
        buf = b""
        while len(buf) < size:
            chunk = s.recv(min(65536, size - len(buf)))
            if not chunk:
                break
            buf += chunk
        return buf if len(buf) == size else None
    except OSError:
        return None
    finally:
        try:
            s.close()
        except Exception:
            pass


def start_instance_socket():
    """绑定本地端口作为单实例锁, 并监听带 Token 校验的本地控制指令。返回 socket 或 None。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", SINGLE_INSTANCE_PORT))
    except OSError:
        sock.close()
        return None
    sock.listen(4)

    token = secrets.token_hex(16)
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(IPC_TOKEN_PATH, "w", encoding="ascii") as f:
            f.write(token)
    except OSError as exc:
        logging.warning("写入 IPC Token 失败: %s", exc)
        token = ""

    def acceptor():
        while True:
            try:
                conn, _ = sock.accept()
            except OSError:
                return
            try:
                conn.settimeout(3.0)
                data = conn.recv(256)
                line = data.decode("ascii", errors="ignore").strip()
                if token:
                    parts = line.split(None, 2)
                    if len(parts) < 3 or parts[0].upper() != "AUTH" or not hmac.compare_digest(parts[1], token):
                        logging.warning("拒绝未授权的本地 IPC 请求")
                        continue
                    cmd = parts[2].upper()
                else:
                    cmd = line.upper()
                if cmd.startswith("QUIT"):
                    logging.info("收到外部停止指令")
                    if _APP is not None:
                        _APP._on_quit()
                elif cmd.startswith("RELOAD"):
                    logging.info("收到外部重载配置指令")
                    if _APP is not None:
                        _APP.reload_config()
                elif cmd.startswith("FRAME"):
                    frame = _APP.monitor.get_last_frame() if _APP is not None else None
                    if frame is None:
                        conn.sendall(struct.pack(">I", 0))
                    else:
                        import cv2 as _cv2
                        ok, buf = _cv2.imencode(".jpg", frame, [int(_cv2.IMWRITE_JPEG_QUALITY), 92])
                        if ok:
                            payload = buf.tobytes()
                            conn.sendall(struct.pack(">I", len(payload)) + payload)
                        else:
                            conn.sendall(struct.pack(">I", 0))
            except Exception:
                pass
            finally:
                try:
                    conn.close()
                except Exception:
                    pass

    threading.Thread(target=acceptor, name="ipc", daemon=True).start()
    return sock


# ---------------------------------------------------------------- 自检
def selftest(cfg, on_result=None):
    """摄像头自检。

    优先向"正在运行的托盘程序"索取一帧实时画面来检测:
      - 与实际监控用的是同一路画面, 结果一致
      - 不会与托盘程序抢摄像头(两个进程同时开 DSHOW 会把画面瓜分, 亮度掉一半, 导致误判没人)
    托盘程序没运行时, 才退化为自己打开摄像头抓 30 帧。
    """
    import cv2
    import numpy as np
    os.makedirs(LOG_DIR, exist_ok=True)

    frames = []
    source = ""
    jpeg = request_frame_from_instance(timeout=5.0)
    if jpeg:
        img = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is not None:
            frames = [img]
            source = "运行中的托盘程序实时画面"
    if not frames:
        cap = None
        backend = None
        for b, name in ((cv2.CAP_DSHOW, "DSHOW"), (cv2.CAP_MSMF, "MSMF"), (cv2.CAP_ANY, "ANY")):
            cap = cv2.VideoCapture(cfg["camera_index"], b)
            if cap.isOpened():
                backend = name
                break
            cap.release()
            cap = None
        if cap is None:
            tip = "自检失败: 无法打开摄像头 %s(托盘程序未运行, 只能直接开摄像头)" % cfg["camera_index"]
            safe_print(tip)
            logging.error(tip)
            if on_result:
                on_result(tip)
            return 2
        for _ in range(30):
            ok, f = cap.read()
            if not ok:
                break
            frames.append(f)
        cap.release()
        source = "直接打开摄像头 index=%s backend=%s" % (cfg["camera_index"], backend)

    model = resolve_model_path(cfg["model_file"])
    detector = None
    if os.path.isfile(model):
        detector = _create_face_detector(
            cv2, model, (cfg["frame_width"], cfg["frame_height"]),
            cfg["detect_score"], cfg["nms_threshold"])
    else:
        safe_print("警告: 未找到模型 %s" % model)
        logging.warning("自检: 未找到模型 %s", model)

    # 复用 FaceMonitor 的眼睛可见性判定逻辑(只借方法, 不启动线程)
    _mon = FaceMonitor(cfg)

    hit = 0          # 眼睛可见(正脸)的帧数
    total_faces = 0   # 检测到人脸(但可能侧脸)的帧数
    brightness = 0.0
    for f in frames:
        brightness = float(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY).mean())
        if detector is not None:
            det, valid = _mon._detect_frame(cv2, detector, f, brightness, try_clahe_fallback=True)
            if det is not None and len(det) > 0:
                total_faces += 1
            if valid:
                hit += 1
    total = len(frames)
    snap = os.path.join(LOG_DIR, "selftest_frame.jpg")
    if frames:
        try:
            _imwrite_unicode(snap, frames[-1])
        except Exception:
            pass

    if total == 0:
        tip = "自检失败: 读不到画面"
    elif brightness < cfg["black_threshold"]:
        tip = "画面几乎全黑: 请打开 ThinkShutter 物理遮挡, 并允许应用访问摄像头"
    elif hit == 0 and total_faces == 0:
        tip = "有画面但没检测到人脸(来源: %s, 亮度 %.1f): 请确认人坐在摄像头正前方" % (source, brightness)
    elif hit == 0 and total_faces > 0:
        tip = "检测到人脸但没看到眼睛(来源: %s, 亮度 %.1f): 请正脸面对摄像头, 不要侧身或低头" % (source, brightness)
    else:
        tip = "自检通过: 看到眼睛 %d/%d 帧 (来源: %s, 亮度 %.1f)" % (hit, total, source, brightness)
    safe_print(tip)
    logging.info("自检: %s, 快照: %s", tip, snap)
    if on_result:
        on_result(tip)
    return 0 if (total and hit) else 2


# ---------------------------------------------------------------- 入口
def main():
    parser = argparse.ArgumentParser(description="PC 离开自动锁屏")
    parser.add_argument("--selftest", action="store_true", help="摄像头与人脸检测自检")
    parser.add_argument("--install-autostart", action="store_true", help="注册登录自启")
    parser.add_argument("--uninstall-autostart", action="store_true", help="取消登录自启")
    parser.add_argument("--stop", action="store_true", help="停止正在运行的实例")
    parser.add_argument("--dry-run", action="store_true", help="安全模式: 只提示不真的锁屏")
    parser.add_argument("--settings", action="store_true", help="打开设置面板(打包版内部入口)")
    parser.add_argument("--overlay", type=float, default=None, help="显示锁屏前预警浮层(内部入口)")
    args = parser.parse_args()

    setup_logging()
    ensure_config_file()
    if args.overlay is not None:
        try:
            import overlay
            overlay.show_overlay(args.overlay, dry_run=args.dry_run)
            return 0
        except Exception as exc:
            logging.debug("浮层预警退出: %s", exc)
            return 1
    if args.settings:
        try:
            import settings_ui
            return settings_ui.main()
        except Exception as exc:
            logging.exception("设置面板启动失败: %s", exc)
            return 1
    cfg = load_config()
    if args.dry_run:
        cfg["dry_run_lock"] = True

    if args.install_autostart:
        set_autostart(True)
        safe_print("已设置登录自启: %s" % autostart_command())
        return 0
    if args.uninstall_autostart:
        set_autostart(False)
        safe_print("已取消登录自启")
        return 0
    if args.stop:
        return 0 if send_stop() else 1
    if args.selftest:
        return selftest(cfg)

    global _APP
    holder = start_instance_socket()
    if holder is None:
        logging.warning("已有实例在运行, 本次退出")
        safe_print("程序已在运行, 请使用托盘图标或 停止.bat 退出")
        return 0

    logging.info("=== PC 离开自动锁屏 启动 ===")
    monitor = FaceMonitor(cfg)
    monitor.thread = threading.Thread(target=monitor.run, name="face-detector", daemon=True)
    monitor.thread.start()

    # 截图管理器: 摄像头画面直接向检测线程索取, 不另开摄像头
    shot = ScreenshotManager(cfg, BASE_DIR, get_camera_frame=monitor.get_last_frame)
    monitor.screenshot = shot
    shot.start()

    app = TrayApp(cfg, monitor)
    _APP = app

    try:
        app.run()
    except KeyboardInterrupt:
        pass
    finally:
        monitor.stop_event.set()
        try:
            shot.stop()
        except Exception:
            pass
        try:
            if monitor.thread is not None and monitor.thread.is_alive():
                monitor.thread.join(timeout=2.0)
        except Exception:
            pass
        try:
            holder.close()
        except Exception:
            pass
        try:
            if os.path.isfile(IPC_TOKEN_PATH):
                os.remove(IPC_TOKEN_PATH)
        except OSError:
            pass
        logging.info("=== 已退出 ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
