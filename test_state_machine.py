# -*- coding: utf-8 -*-
"""状态机自测: 用合成画面替代真实摄像头, 验证锁屏触发逻辑。"""
import os, sys, time, threading, cv2, numpy as np

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
os.environ.setdefault("PYTHONIOENCODING", "utf-8")

import pc_monitor as pm

pm.setup_logging()

LENA = os.path.join(pm.MODEL_DIR, "face.jpg")


class FakeCap(object):
    """模拟摄像头: 一直输出同一张图。"""

    def __init__(self, img):
        self.img = img
        self.released = False

    def read(self):
        return True, self.img.copy()

    def set(self, *a):
        pass

    def release(self):
        self.released = True


def make_bg(w=640, h=480):
    img = np.full((h, w, 3), 60, np.uint8)
    cv2.putText(img, "no person here", (150, 240), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (200, 200, 200), 3)
    return img


def make_face():
    img = make_bg()
    face = cv2.imread(LENA)
    face = cv2.resize(face, (240, 240))
    img[120:360, 200:440] = face
    return img


def run_case(name, img, expect_lock, cfg_over):
    cfg = dict(pm.DEFAULT_CONFIG)
    cfg.update({
        "require_idle": False,
        "exempt_fullscreen": False,
        "exempt_processes": [],
        "lock_warning_overlay": False,
    })
    cfg.update(cfg_over)
    cfg["dry_run_lock"] = True   # 测试绝不真的锁屏
    mon = pm.FaceMonitor(cfg)
    cap = FakeCap(img)
    mon._open_camera = lambda cv2_mod: cap
    t = threading.Thread(target=mon.run, daemon=True)
    t.start()
    deadline = time.time() + (cfg_over.get("_wait", 8))
    locked_logged = False
    while time.time() < deadline:
        time.sleep(0.5)
        st = mon.snapshot()
        if st["state"] == pm.STATE_FACE and not expect_lock:
            print("[%s] 检测到人脸, 状态正确" % name)
            mon.stop_event.set()
            return 0
        if expect_lock and mon.lock_count >= 1:
            locked_logged = True
            break
    mon.stop_event.set()
    if expect_lock:
        ok = locked_logged and mon.face_count == 0 and mon.lock_count >= 1
        print("[%s] 无人计时达到 %.0f 秒 -> 触发锁定分支: %s (人脸帧数=%d)"
              % (name, cfg["lock_after_seconds"], ok, mon.face_count))
        return 0 if ok else 1
    print("[%s] 期望检测到人脸但未成功" % name)
    return 1


def main():
    import urllib.request
    if not os.path.isfile(LENA):
        urllib.request.urlretrieve(
            "https://raw.githubusercontent.com/opencv/opencv/master/samples/data/lena.jpg", LENA)
    rc = 0
    rc |= run_case("无人场景", make_bg(), True,
                   {"lock_after_seconds": 3, "startup_grace_seconds": 0, "_wait": 12})
    rc |= run_case("有人场景", make_face(), False,
                   {"lock_after_seconds": 3, "startup_grace_seconds": 0, "_wait": 8})
    print("测试结果:", "全部通过" if rc == 0 else "存在失败")
    return rc


if __name__ == "__main__":
    sys.exit(main())
