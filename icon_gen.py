# -*- coding: utf-8 -*-
"""生成托盘图标(不同状态不同颜色), 无第三方图标素材依赖。"""

import os
from PIL import Image, ImageDraw

SIZES = (16, 24, 32, 48, 64, 128, 256)

COLORS = {
    "face": (46, 204, 113),       # 绿: 有人
    "noface": (243, 156, 18),     # 橙: 没人, 即将锁定
    "nosignal": (149, 165, 166),  # 灰: 摄像头无信号
    "dark": (127, 140, 141),      # 深灰: 环境过暗
    "paused": (52, 152, 219),     # 蓝: 已暂停
    "locked": (231, 76, 60),      # 红: 已锁定
}


def _draw_icon(size, rgb):
    s = size
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    u = s / 256.0  # 设计基准 256

    # 圆角底板
    radius = int(48 * u)
    d.rounded_rectangle([0, 0, s - 1, s - 1], radius=radius, fill=rgb + (255,))

    # 摄像头机身
    body = [int(30 * u), int(78 * u), int(226 * u), int(182 * u)]
    d.rounded_rectangle(body, radius=int(18 * u), fill=(255, 255, 255, 255))
    # 机身上方的取景/遮光罩
    d.rounded_rectangle(
        [int(96 * u), int(58 * u), int(160 * u), int(86 * u)],
        radius=int(12 * u), fill=(255, 255, 255, 255),
    )
    # 镜头外圈
    cx, cy, r_out = int(128 * u), int(130 * u), int(50 * u)
    d.ellipse([cx - r_out, cy - r_out, cx + r_out, cy + r_out], fill=(255, 255, 255, 255))
    r_in = int(36 * u)
    d.ellipse([cx - r_in, cy - r_in, cx + r_in, cy + r_in], fill=rgb + (255,))
    # 镜头里的小人头
    head_r = int(13 * u)
    head_cy = cy - int(8 * u)
    d.ellipse([cx - head_r, head_cy - head_r, cx + head_r, head_cy + head_r],
              fill=(255, 255, 255, 255))
    d.pieslice(
        [cx - int(20 * u), head_cy + int(6 * u), cx + int(20 * u), head_cy + int(38 * u)],
        start=180, end=360, fill=(255, 255, 255, 255),
    )
    # 右上角状态小圆点
    r_dot = int(26 * u)
    d.ellipse([s - int(64 * u), int(30 * u), s - int(64 * u) + 2 * r_dot, int(30 * u) + 2 * r_dot],
              fill=(255, 255, 255, 235))
    d.ellipse([s - int(58 * u), int(36 * u), s - int(58 * u) + 2 * int(20 * u), int(36 * u) + 2 * int(20 * u)],
              fill=rgb + (255,))
    return img


def build_icons(out_dir):
    icons = {}
    can_write = True
    try:
        os.makedirs(out_dir, exist_ok=True)
    except OSError:
        can_write = False
    for name, rgb in COLORS.items():
        base = _draw_icon(256, rgb)
        icons[name] = base
        if not can_write:
            continue
        png_path = os.path.join(out_dir, "icon_%s.png" % name)
        ico_path = os.path.join(out_dir, "icon_%s.ico" % name)
        try:
            if not os.path.isfile(png_path):
                base.save(png_path)
            if not os.path.isfile(ico_path):
                base.save(ico_path, sizes=[(x, x) for x in SIZES])
        except OSError:
            can_write = False
    return icons


if __name__ == "__main__":
    import sys
    target = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
    build_icons(target)
    print("图标已生成到", target)
