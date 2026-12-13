# -*- coding: utf-8 -*-
"""PC 离开自动锁屏 —— 设置面板(中文)

独立进程运行, 通过 config.json 与主实例通信:
  - 保存后主实例会自动热重载, 无需重启程序
"""

import os
import sys
import json
import socket
import threading
import queue
import tkinter as tk
from tkinter import ttk, messagebox

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

import pc_monitor as pm  # noqa: E402

SETTINGS_PORT = 45772

RESOLUTIONS = [("640x480", 640, 480), ("1280x720", 1280, 720), ("1920x1080", 1920, 1080)]

FIELD_TEXT = {
    "lock": "锁定策略",
    "camera": "摄像头与检测",
    "guard": "防误锁保护",
    "system": "系统与自启",
    "shot": "截图",
}


class SettingsPanel(object):
    def __init__(self):
        self.cfg = pm.load_config()
        self.vars = {}
        self._result_q = queue.Queue()
        self._polling = False

        self.root = tk.Tk()
        self.root.title("PC 离开自动锁屏 · 设置")
        self.root.resizable(False, False)
        try:
            self.root.iconbitmap(os.path.join(pm.ICON_DIR, "icon_face.ico"))
        except Exception:
            pass
        self._build()
        self._load_values()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # ---------------------------------------------------------------- UI
    def _build(self):
        pad = {"padx": 10, "pady": 5}
        wrap = ttk.Frame(self.root, padding=12)
        wrap.pack(fill="both", expand=True)

        # ---- 锁定策略 ----
        f1 = ttk.LabelFrame(wrap, text=FIELD_TEXT["lock"], padding=8)
        f1.grid(row=0, column=0, sticky="ew", padx=4, pady=4)
        self._row(f1, 0, "无人持续多久后锁屏(秒)", "lock_after_seconds", 1, 600, 1)
        self._row(f1, 1, "锁定后冷却时间(秒)", "lock_cooldown_seconds", 0, 600, 10)
        self._row(f1, 2, "启动后宽限期(秒)", "startup_grace_seconds", 0, 120, 5)
        self._check(f1, 3, "安全模式(只弹提示, 不真的锁屏)", "dry_run_lock")
        self._check(f1, 4, "锁屏时弹出系统通知", "notify_on_lock")

        # ---- 摄像头与检测 ----
        f2 = ttk.LabelFrame(wrap, text=FIELD_TEXT["camera"], padding=8)
        f2.grid(row=0, column=1, sticky="ew", padx=4, pady=4)
        self._row(f2, 0, "摄像头序号(笔记本自带一般是 0)", "camera_index", 0, 9, 1)
        self._combo(f2, 1, "抓取分辨率", "resolution")
        self._row(f2, 2, "人脸置信度阈值(越小越灵敏)", "detect_score", 0.1, 0.9, 0.05)
        self._row(f2, 3, "检测间隔(毫秒)", "detect_interval_ms", 50, 2000, 50)
        self._row(f2, 4, "人脸框重叠阈值 NMS", "nms_threshold", 0.1, 0.9, 0.05)
        self._check(f2, 5, "需要看到眼睛(正脸)才算人在", "require_eyes_visible")
        self._row(f2, 6, "两眼间距/脸宽最小比值(低于=侧脸)", "eye_dist_ratio_min", 0.1, 0.5, 0.01)
        self._row(f2, 7, "最小人脸宽度占比(过滤远处路人)", "min_face_width_ratio", 0.0, 0.5, 0.01)
        self._row(f2, 8, "无人防抖缓冲(秒, 防低头误报)", "noface_confirm_seconds", 0.0, 30.0, 0.5)

        # ---- 防误锁保护 ----
        f3 = ttk.LabelFrame(wrap, text=FIELD_TEXT["guard"], padding=8)
        f3.grid(row=1, column=0, sticky="ew", padx=4, pady=4)
        self._row(f3, 0, "全黑判定亮度(低于视为无信号)", "black_threshold", 0, 50, 1)
        self._row(f3, 1, "无信号持续(秒)后提示", "black_seconds", 1, 120, 1)
        self._row(f3, 2, "环境过暗不锁屏亮度(低于不锁)", "min_brightness", 0, 200, 1)
        self._check(f3, 3, "键鼠活跃免锁(静止后才锁屏)", "require_idle")
        self._row(f3, 4, "键鼠静止时长(秒)", "idle_seconds", 1, 3600, 1)
        self._check(f3, 5, "全屏视频/PPT演示自动免锁", "exempt_fullscreen")
        self._check(f3, 6, "锁屏前弹出顶部倒计时浮层", "lock_warning_overlay")

        # ---- 系统与自启 ----
        f4 = ttk.LabelFrame(wrap, text=FIELD_TEXT["system"], padding=8)
        f4.grid(row=1, column=1, sticky="ew", padx=4, pady=4)
        self._check(f4, 0, "开机(登录)后自动运行", "autostart")
        ttk.Label(f4, text="已注册的自启命令:").grid(row=1, column=0, columnspan=2, sticky="w", **pad)
        self.path_label = ttk.Label(f4, text=pm.autostart_command(), foreground="#555555")
        self.path_label.grid(row=2, column=0, columnspan=2, sticky="w", padx=10)

        ttk.Separator(f4).grid(row=3, column=0, columnspan=2, sticky="ew", pady=8)
        ttk.Button(f4, text="摄像头自检", command=self._on_selftest).grid(row=4, column=0, sticky="w", **pad)
        self.test_label = ttk.Label(f4, text="尚未自检", foreground="#555555")
        self.test_label.grid(row=4, column=1, sticky="w", **pad)

        # ---- 截图 ----
        f5 = ttk.LabelFrame(wrap, text=FIELD_TEXT["shot"], padding=8)
        f5.grid(row=2, column=0, columnspan=2, sticky="ew", padx=4, pady=4)
        self._check(f5, 0, "启用截图(多显示器整屏 + 摄像头画面叠加)", "screenshot_enabled")
        self._check2(f5, 1, 0, "无人时截图", "screenshot_on_noface")
        self._check2(f5, 1, 1, "有人时截图", "screenshot_on_face")
        self._check2(f5, 2, 0, "锁屏时截图", "screenshot_on_lock")
        self._check2(f5, 2, 1, "叠加摄像头画面", "screenshot_camera_overlay")
        self._row(f5, 3, "定时截图间隔(秒, 0 = 不定时)", "screenshot_interval_seconds", 0, 3600, 60)
        self._row(f5, 4, "旧截图保留天数(0 = 不按天清理)", "screenshot_retention_days", 0, 365, 1)
        self._row(f5, 5, "最多保留张数(0 = 不限量)", "screenshot_max_files", 0, 9999, 50)
        ttk.Label(f5, text="保存目录:").grid(row=6, column=0, sticky="w", padx=6, pady=4)
        shot_rel = str(self.cfg.get("screenshot_dir", "shots") or "shots")
        shot_dir = os.path.normpath(shot_rel if os.path.isabs(shot_rel) else os.path.join(pm.BASE_DIR, shot_rel))
        ttk.Label(f5, text=shot_dir, foreground="#555555").grid(
            row=6, column=1, sticky="w", padx=6, pady=4)

        # ---- 底部按钮 ----
        bottom = ttk.Frame(wrap)
        bottom.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(12, 0))
        ttk.Button(bottom, text="恢复默认", command=self._on_reset).pack(side="left")
        ttk.Button(bottom, text="取消", command=self._on_close).pack(side="right", padx=6)
        ttk.Button(bottom, text="保存并生效", command=self._on_save).pack(side="right")

        ttk.Label(wrap, text="提示: 保存后正在运行的托盘程序会自动应用新配置, 不需要重启。",
                  foreground="#888888").grid(row=4, column=0, columnspan=2, sticky="w", pady=(8, 0))

        for col in (0, 1):
            wrap.columnconfigure(col, weight=1)

    def _row(self, frame, idx, label, key, lo, hi, step):
        ttk.Label(frame, text=label).grid(row=idx, column=0, sticky="w", padx=6, pady=4)
        var = tk.StringVar()
        self.vars[key] = var
        sb = ttk.Spinbox(frame, from_=lo, to=hi, increment=step, textvariable=var, width=10)
        sb.grid(row=idx, column=1, sticky="w", padx=6, pady=4)

    def _check(self, frame, idx, label, key):
        var = tk.BooleanVar()
        self.vars[key] = var
        ttk.Checkbutton(frame, text=label, variable=var).grid(row=idx, column=0, columnspan=2,
                                                              sticky="w", padx=6, pady=4)

    def _check2(self, frame, idx, col, label, key):
        """不跨列的复选框(同一行放两个)。"""
        var = tk.BooleanVar()
        self.vars[key] = var
        ttk.Checkbutton(frame, text=label, variable=var).grid(row=idx, column=col, sticky="w",
                                                                padx=6, pady=4)

    def _combo(self, frame, idx, label, key):
        ttk.Label(frame, text=label).grid(row=idx, column=0, sticky="w", padx=6, pady=4)
        var = tk.StringVar()
        self.vars[key] = var
        box = ttk.Combobox(frame, textvariable=var, values=[r[0] for r in RESOLUTIONS],
                           state="readonly", width=12)
        box.grid(row=idx, column=1, sticky="w", padx=6, pady=4)

    # ---------------------------------------------------------------- 取值
    def _load_values(self):
        c = self.cfg
        self.vars["lock_after_seconds"].set(str(c.get("lock_after_seconds", 10)))
        self.vars["lock_cooldown_seconds"].set(str(c.get("lock_cooldown_seconds", 60)))
        self.vars["startup_grace_seconds"].set(str(c.get("startup_grace_seconds", 8)))
        self.vars["dry_run_lock"].set(bool(c.get("dry_run_lock", False)))
        self.vars["notify_on_lock"].set(bool(c.get("notify_on_lock", True)))
        self.vars["camera_index"].set(str(c.get("camera_index", 0)))
        self.vars["resolution"].set("%dx%d" % (c.get("frame_width", 640), c.get("frame_height", 480)))
        self.vars["detect_score"].set(str(c.get("detect_score", 0.6)))
        self.vars["detect_interval_ms"].set(str(c.get("detect_interval_ms", 150)))
        self.vars["nms_threshold"].set(str(c.get("nms_threshold", 0.3)))
        self.vars["require_eyes_visible"].set(bool(c.get("require_eyes_visible", True)))
        self.vars["eye_dist_ratio_min"].set(str(c.get("eye_dist_ratio_min", 0.25)))
        self.vars["min_face_width_ratio"].set(str(c.get("min_face_width_ratio", 0.06)))
        self.vars["noface_confirm_seconds"].set(str(c.get("noface_confirm_seconds", 1.5)))
        self.vars["black_threshold"].set(str(c.get("black_threshold", 2)))
        self.vars["black_seconds"].set(str(c.get("black_seconds", 5)))
        self.vars["min_brightness"].set(str(c.get("min_brightness", 12)))
        self.vars["require_idle"].set(bool(c.get("require_idle", True)))
        self.vars["idle_seconds"].set(str(c.get("idle_seconds", 5)))
        self.vars["exempt_fullscreen"].set(bool(c.get("exempt_fullscreen", True)))
        self.vars["lock_warning_overlay"].set(bool(c.get("lock_warning_overlay", True)))
        self.vars["autostart"].set(pm.is_autostart_enabled())
        self.vars["screenshot_enabled"].set(bool(c.get("screenshot_enabled", False)))
        self.vars["screenshot_on_noface"].set(bool(c.get("screenshot_on_noface", True)))
        self.vars["screenshot_on_face"].set(bool(c.get("screenshot_on_face", True)))
        self.vars["screenshot_on_lock"].set(bool(c.get("screenshot_on_lock", True)))
        self.vars["screenshot_camera_overlay"].set(bool(c.get("screenshot_camera_overlay", True)))
        self.vars["screenshot_interval_seconds"].set(str(int(c.get("screenshot_interval_seconds", 0))))
        self.vars["screenshot_retention_days"].set(str(int(c.get("screenshot_retention_days", 7))))
        self.vars["screenshot_max_files"].set(str(int(c.get("screenshot_max_files", 500))))

    @staticmethod
    def _check_range(val, lo, hi, label):
        if val < lo or val > hi:
            raise ValueError("%s 必须在 %s ~ %s 之间" % (label, lo, hi))
        return val

    def _collect(self):
        c = dict(self.cfg)
        c["lock_after_seconds"] = self._check_range(
            float(self.vars["lock_after_seconds"].get()), 1.0, 3600.0, "无人锁屏秒数")
        c["lock_cooldown_seconds"] = self._check_range(
            float(self.vars["lock_cooldown_seconds"].get()), 0.0, 3600.0, "锁定冷却时间")
        c["startup_grace_seconds"] = self._check_range(
            float(self.vars["startup_grace_seconds"].get()), 0.0, 600.0, "启动宽限期")
        c["dry_run_lock"] = bool(self.vars["dry_run_lock"].get())
        c["notify_on_lock"] = bool(self.vars["notify_on_lock"].get())
        c["camera_index"] = self._check_range(
            int(self.vars["camera_index"].get()), 0, 16, "摄像头序号")
        res = self.vars["resolution"].get()
        for name, w, h in RESOLUTIONS:
            if name == res:
                c["frame_width"], c["frame_height"] = w, h
        c["detect_score"] = self._check_range(
            float(self.vars["detect_score"].get()), 0.05, 0.99, "人脸置信度阈值")
        c["detect_interval_ms"] = self._check_range(
            int(self.vars["detect_interval_ms"].get()), 50, 5000, "检测间隔")
        c["nms_threshold"] = self._check_range(
            float(self.vars["nms_threshold"].get()), 0.05, 0.99, "NMS 阈值")
        c["require_eyes_visible"] = bool(self.vars["require_eyes_visible"].get())
        c["eye_dist_ratio_min"] = self._check_range(
            float(self.vars["eye_dist_ratio_min"].get()), 0.05, 0.6, "两眼间距最小比值")
        c["min_face_width_ratio"] = self._check_range(
            float(self.vars["min_face_width_ratio"].get()), 0.0, 0.5, "最小人脸宽度占比")
        c["noface_confirm_seconds"] = self._check_range(
            float(self.vars["noface_confirm_seconds"].get()), 0.0, 30.0, "无人防抖缓冲")
        c["black_threshold"] = self._check_range(
            float(self.vars["black_threshold"].get()), 0.0, 100.0, "全黑判定亮度")
        c["black_seconds"] = self._check_range(
            float(self.vars["black_seconds"].get()), 0.5, 300.0, "无信号持续秒数")
        c["min_brightness"] = self._check_range(
            float(self.vars["min_brightness"].get()), 0.0, 255.0, "环境过暗亮度")
        c["require_idle"] = bool(self.vars["require_idle"].get())
        c["idle_seconds"] = self._check_range(
            float(self.vars["idle_seconds"].get()), 1.0, 7200.0, "键鼠静止时长")
        c["exempt_fullscreen"] = bool(self.vars["exempt_fullscreen"].get())
        c["lock_warning_overlay"] = bool(self.vars["lock_warning_overlay"].get())
        c["screenshot_enabled"] = bool(self.vars["screenshot_enabled"].get())
        c["screenshot_on_noface"] = bool(self.vars["screenshot_on_noface"].get())
        c["screenshot_on_face"] = bool(self.vars["screenshot_on_face"].get())
        c["screenshot_on_lock"] = bool(self.vars["screenshot_on_lock"].get())
        c["screenshot_camera_overlay"] = bool(self.vars["screenshot_camera_overlay"].get())
        c["screenshot_interval_seconds"] = self._check_range(
            int(float(self.vars["screenshot_interval_seconds"].get() or 0)), 0, 86400, "定时截图间隔")
        c["screenshot_retention_days"] = self._check_range(
            int(float(self.vars["screenshot_retention_days"].get() or 0)), 0, 3650, "旧截图保留天数")
        c["screenshot_max_files"] = self._check_range(
            int(float(self.vars["screenshot_max_files"].get() or 0)), 0, 99999, "最多保留张数")
        return c

    # ---------------------------------------------------------------- 动作
    def _on_save(self):
        try:
            cfg = self._collect()
        except (ValueError, TypeError) as exc:
            messagebox.showerror("保存失败", "参数填写有误: %s" % exc)
            return
        try:
            with open(pm.CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(cfg, f, indent=2, ensure_ascii=False)
            pm.set_autostart(bool(self.vars["autostart"].get()))
        except Exception as exc:
            messagebox.showerror("保存失败", str(exc))
            return
        running = pm.send_command("RELOAD")
        if running:
            messagebox.showinfo("已保存", "配置已保存, 正在运行的托盘程序已自动生效。")
        else:
            messagebox.showinfo("已保存", "配置已保存。下次启动程序时生效。")
        self._on_close()

    def _on_reset(self):
        self.cfg = dict(pm.DEFAULT_CONFIG)
        self._load_values()
        messagebox.showinfo("已恢复默认", "界面已恢复默认值, 点击“保存并生效”后写入配置。")

    def _on_selftest(self):
        """子线程做检测, 结果经队列回主线程刷新(跨线程直接调 tkinter 不安全)。"""
        try:
            cfg = self._collect()
        except (ValueError, TypeError) as exc:
            messagebox.showerror("自检失败", "参数填写有误: %s" % exc)
            return
        self.test_label.configure(text="自检中…", foreground="#555555")

        def worker():
            try:
                pm.selftest(cfg, on_result=self._result_q.put)
            except Exception as exc:
                self._result_q.put("自检异常: %s" % exc)

        threading.Thread(target=worker, name="selftest", daemon=True).start()
        if not self._polling:
            self._polling = True
            self.root.after(200, self._poll_test_result)

    def _poll_test_result(self):
        try:
            while True:
                txt = self._result_q.get_nowait()
                self.test_label.configure(text=txt, foreground="#333333")
        except queue.Empty:
            pass
        self.root.after(200, self._poll_test_result)

    def _on_close(self):
        try:
            self.root.destroy()
        except Exception:
            pass

    def run(self):
        self.root.mainloop()


def already_running():
    """避免重复打开多个设置窗口。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", SETTINGS_PORT))
    except OSError:
        s.close()
        return True
    s.listen(1)
    globals()["_SOCKET"] = s
    return False


def main():
    if already_running():
        print("设置面板已在运行")
        return 0
    SettingsPanel().run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
