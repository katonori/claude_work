#!/usr/bin/env python3
"""元の線画PNGと、トレースしたSVGの差を測る。

使い方:
  python evaluate.py 元.png 出力.svg [--invert] [--tol 1] [--diff 差分.png]

指標(どれも 0〜1、大きいほど元に近い。※幅比だけは 1 が理想):
  IoU        インクのピクセルがどれだけ重なるか(厳しい。線が1px ずれると下がる)
  許容Dice@tol  インクのピクセルのうち、相手のインクから tol px 以内にある割合(両方向の平均)。
             1pxのずれは許すので、見た目の近さの総合点にはこれを使う
  再現率@tol  元の線(の骨格)のうち、SVGの線から tol px 以内にある割合 = 線の取りこぼしの少なさ
  適合率@tol  SVGの線(の骨格)のうち、元の線から tol px 以内にある割合 = 余計な線の少なさ
  骨格F1@tol 上の2つの調和平均。線の位置だけを見る補助(太さは見ない)
  幅比       SVGの平均線幅 / 元の平均線幅(1に近いほど太さが同じ)

差分画像: 黒=両方にある / 赤=元だけにある(取りこぼし) / 青=SVGだけにある(余計)
"""
import argparse
import io
import os
import re

import numpy as np
from PIL import Image


def rasterize(svg_path, size):
    import cairosvg

    png = cairosvg.svg2png(url=svg_path, output_width=size[0], output_height=size[1], background_color="white")
    return Image.open(io.BytesIO(png)).convert("L")


def ink_mask(gray, invert=False, threshold=128):
    g = np.array(gray)
    return g > (255 - threshold) if invert else g < threshold


def evaluate(png, svg, invert=False, tol=2.0, diff_path=None):
    from scipy.ndimage import distance_transform_edt
    from skimage.morphology import skeletonize

    orig = Image.open(png).convert("L")
    A = ink_mask(orig, invert)  # 元
    # SVGは常に「白地に黒線」で描くので invert なし
    B = ink_mask(rasterize(svg, orig.size), invert=False)
    if invert:
        # 元が黒地に白線のとき、A は既に「線=True」になっているのでそのまま比較できる
        pass

    inter, union = (A & B).sum(), (A | B).sum()
    iou = inter / union if union else 1.0

    dA = distance_transform_edt(~A)  # 元のインクまでの距離
    dB = distance_transform_edt(~B)
    # 許容つき一致(インクのピクセル単位): 相手のインクから tol px 以内なら一致とみなす
    tdice = (
        ((dB[A] <= tol).sum() + (dA[B] <= tol).sum()) / (A.sum() + B.sum()) if (A.sum() + B.sum()) else 1.0
    )
    skA, skB = skeletonize(A), skeletonize(B)
    recall = float((dB[skA] <= tol).mean()) if skA.any() else 1.0
    precision = float((dA[skB] <= tol).mean()) if skB.any() else 1.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    widthA = A.sum() / max(1, skA.sum())
    widthB = B.sum() / max(1, skB.sum())

    if diff_path:
        img = np.full(A.shape + (3,), 255, np.uint8)
        img[A & B] = (0, 0, 0)
        img[A & ~B] = (230, 40, 40)
        img[~A & B] = (40, 80, 230)
        Image.fromarray(img).save(diff_path)

    txt = open(svg, encoding="utf-8").read()
    return {
        "IoU": round(float(iou), 4),
        f"許容Dice@{tol:g}px": round(float(tdice), 4),
        f"再現率@{tol:g}px": round(recall, 4),
        f"適合率@{tol:g}px": round(precision, 4),
        f"骨格F1@{tol:g}px": round(f1, 4),
        "幅比": round(float(widthB / widthA), 3),
        "パス数": len(re.findall(r"<path\b", txt)),
        "サイズKB": round(os.path.getsize(svg) / 1024, 1),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("png")
    ap.add_argument("svg")
    ap.add_argument("--invert", action="store_true", help="元PNGが黒地に白線のとき")
    ap.add_argument("--tol", type=float, default=1.0, help="許容ずれ(px)")
    ap.add_argument("--diff", help="差分画像の保存先")
    a = ap.parse_args()
    for k, v in evaluate(a.png, a.svg, a.invert, a.tol, a.diff).items():
        print(f"{k:>10}: {v}")


if __name__ == "__main__":
    main()
