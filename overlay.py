# -*- coding: utf-8 -*-
"""PC 离开自动锁屏 —— 锁屏前轻量浮层预警窗口(独立进程)。

特性:
  - 屏幕顶部居中、半透明、置顶、不抢占当前窗口焦点、不占任务栏图标
  - 倒计时归零自动退出; 若主程序检测到人回来或键鼠活动, 直接终止本进程
"""

import sys
import time
import ctypes
import tkinter as tk


def _apply_noactivate(root):
    """设置 WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST, 避免抢焦点与占任务栏。"""
    try:
        root.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id()
        GWL_EXSTYLE = -20
        WS_EX_TOOLWINDOW = 0x00000080
        WS_EX_TOPMOST = 0x00000008
        WS_EX_NOACTIVATE = 0x08000000
        style = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        style |= (WS_EX_TOOLWINDOW | WS_EX_TOPMOST | WS_EX_NOACTIVATE)
        ctypes.windll.user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
    except Exception:
        pass


def show_overlay(seconds=3.0, dry_run=False):
    seconds = max(0.5, float(seconds))
    deadline = time.time() + seconds

    root = tk.Tk()
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    try:
        root.attributes("-alpha", 0.90)
    except Exception:
        pass

    bg = "#1E222A"
    accent = "#F39C12" if not dry_run else "#3498DB"
    root.configure(bg=accent)

    inner = tk.Frame(root, bg=bg, padx=22, pady=12)
    inner.pack(padx=2, pady=2)

    title_var = tk.StringVar()
    sub_text = "晃动鼠标、按键或正视屏幕即可取消"
    if dry_run:
        sub_text = "[安全模式] 仅模拟提示, 不会真的锁屏"

    lbl_main = tk.Label(
        inner, textvariable=title_var, fg="#FFFFFF", bg=bg,
        font=("Microsoft YaHei UI", 13, "bold"),
    )
    lbl_main.pack()
    lbl_sub = tk.Label(
        inner, text=sub_text, fg="#B8C0CC", bg=bg,
        font=("Microsoft YaHei UI", 9),
    )
    lbl_sub.pack(pady=(3, 0))

    def _update_text():
        remain = deadline - time.time()
        if remain <= 0:
            try:
                root.destroy()
            except Exception:
                pass
            return
        prefix = "[安全模式] " if dry_run else ""
        title_var.set("%s%.1f 秒后自动锁定屏幕" % (prefix, remain))
        root.after(100, _update_text)

    title_var.set("%.1f 秒后自动锁定屏幕" % seconds)
    root.update_idletasks()
    w = root.winfo_reqwidth()
    h = root.winfo_reqheight()
    sw = root.winfo_screenwidth()
    x = max(0, (sw - w) // 2)
    y = 42
    root.geometry("%dx%d+%d+%d" % (w, h, x, y))
    _apply_noactivate(root)
    root.after(100, _update_text)
    root.mainloop()


def main(argv=None):
    args = sys.argv[1:] if argv is None else list(argv)
    sec = 3.0
    dry = False
    for a in args:
        if a == "--dry-run":
            dry = True
        else:
            try:
                sec = float(a)
            except ValueError:
                pass
    show_overlay(sec, dry_run=dry)
    return 0


if __name__ == "__main__":
    sys.exit(main())
