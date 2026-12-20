#!/usr/bin/env python3
"""画像 -> 黒線マスク -> Potrace -> SVG (塗りつぶし輪郭)。

使い方: python trace_svg.py input/x.jpg out/x.svg [--threshold 90] [--turdsize 8]
白背景に黒線の線画PNG(Nano Banana出力)ならそのまま、
カラー画像なら暗い画素だけを線として抜き出す。
"""
import argparse
import numpy as np
import potrace
from PIL import Image


def line_mask(path, threshold):
    img = Image.open(path).convert("RGB")
    a = np.asarray(img).astype(np.int32)
    lum = a.mean(axis=2)
    sat = a.max(axis=2) - a.min(axis=2)  # 彩度: 色付き(青・橙)を線から除く
    return (lum < threshold) & (sat < 60), img.size


def to_svg(mask, size, turdsize, alphamax, opttol):
    w, h = size
    bmp = potrace.Bitmap(~mask)  # potracerはFalse側をトレースする
    plist = bmp.trace(turdsize=turdsize, alphamax=alphamax,
                      opticurve=True, opttolerance=opttol)
    parts = []
    for curve in plist:
        s = curve.start_point
        d = [f"M{s.x:.2f},{s.y:.2f}"]
        for seg in curve.segments:
            if seg.is_corner:
                d.append(f"L{seg.c.x:.2f},{seg.c.y:.2f}L{seg.end_point.x:.2f},{seg.end_point.y:.2f}")
            else:
                d.append(f"C{seg.c1.x:.2f},{seg.c1.y:.2f} {seg.c2.x:.2f},{seg.c2.y:.2f} {seg.end_point.x:.2f},{seg.end_point.y:.2f}")
        d.append("Z")
        parts.append("".join(d))
    path = "".join(parts)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" '
            f'viewBox="0 0 {w} {h}"><rect width="100%" height="100%" fill="#fff"/>'
            f'<path d="{path}" fill="#000" fill-rule="evenodd"/></svg>'), len(plist)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("src"); p.add_argument("dst")
    p.add_argument("--threshold", type=int, default=90)
    p.add_argument("--turdsize", type=int, default=8)
    p.add_argument("--alphamax", type=float, default=1.0)
    p.add_argument("--opttolerance", type=float, default=0.4)
    a = p.parse_args()
    mask, size = line_mask(a.src, a.threshold)
    Image.fromarray(~mask).save(a.dst.rsplit(".", 1)[0] + "_mask.png")
    svg, n = to_svg(mask, size, a.turdsize, a.alphamax, a.opttolerance)
    open(a.dst, "w").write(svg)
    print(f"{a.dst}: {n} paths, {len(svg)//1024} KB")
