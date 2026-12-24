# -*- coding: utf-8 -*-
"""
生成桌面客户端图标 desktop/app.ico（朱砂印章「刑」）。

图标是纯本地绘制的位图，不依赖任何外部素材；字体取系统自带的微软雅黑粗体。
运行：  ./.venv/Scripts/python.exe desktop/make_icon.py
"""
from __future__ import annotations

import os

from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "app.ico")

# 朱砂印泥 + 留白（阴文）
SEAL = (178, 58, 46, 255)
PAPER = (251, 251, 249, 255)
FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simsun.ttc",
]


def _font(size: int) -> ImageFont.FreeTypeFont:
    for path in FONT_CANDIDATES:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    raise SystemExit("未找到可用的中文字体，无法生成图标")


def _draw(size: int) -> Image.Image:
    """按目标尺寸直接绘制（而不是缩小大图），小尺寸下笔画才清晰。"""
    s = size * 4  # 超采样后缩小，边缘更干净
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    pad = max(1, round(s * 0.04))
    radius = round(s * 0.2)
    d.rounded_rectangle([pad, pad, s - pad - 1, s - pad - 1], radius=radius, fill=SEAL)
    # 印框：细白线，模拟印章边栏
    inset = round(s * 0.115)
    d.rounded_rectangle([inset, inset, s - inset - 1, s - inset - 1],
                        radius=round(radius * 0.62), outline=PAPER,
                        width=max(2, round(s * 0.022)))
    font = _font(round(s * 0.5))
    box = d.textbbox((0, 0), "刑", font=font)
    w, h = box[2] - box[0], box[3] - box[1]
    d.text(((s - w) / 2 - box[0], (s - h) / 2 - box[1]), "刑", font=font, fill=PAPER)
    return img.resize((size, size), Image.LANCZOS)


def main() -> None:
    sizes = [16, 24, 32, 48, 64, 128, 256]
    frames = [_draw(n) for n in sizes]
    frames[-1].save(OUT, format="ICO", sizes=[(n, n) for n in sizes], append_images=frames[:-1])
    print(f"icon written: {OUT} ({os.path.getsize(OUT)} bytes)")


if __name__ == "__main__":
    main()
