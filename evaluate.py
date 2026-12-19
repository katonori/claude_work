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

線の分け方(中心線SVGのみ。件数が少ないほどよい):
  急な折れ(要確認)      1本のパスの途中に100°以上の折れがある=別の線をつないだ疑い(耳の先など本物の角も含む)
  極端に短いパス        長さが線幅の3倍未満=ごみ・切れ端の疑い
  同じ所を2度通るパス    離れた区間が線幅以内に近づく=往復・重なりの疑い
  切れすぎ疑い(端の対)   別々のパスの端同士が近く、ほぼ一直線上にある=本来は1本の疑い

差分画像(--diff): 1枚の重ね画像(線のある範囲に切り抜き)。グレー=一致 / 赤=元だけ(取りこぼし) / 青=SVGだけ(余計)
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


def _parse_paths(svg_text):
    """中心線SVG(M/L/Q のみ)から、(点列, 線幅) のリストを取り出す。"""
    gw = re.search(r"<g[^>]*stroke-width=\"([\d.]+)\"", svg_text)
    out = []
    for m in re.finditer(r"<path\b([^>]*)/>", svg_text):
        attrs = m.group(1)
        d = re.search(r'\bd="([^"]+)"', attrs).group(1)
        w = re.search(r'stroke-width="([\d.]+)"', attrs)
        width = float(w.group(1)) if w else (float(gw.group(1)) if gw else 2.0)
        toks = re.findall(r"[MLQCZ]|-?\d+\.?\d*", d)
        pts, i, cur, cmd = [], 0, None, None
        while i < len(toks):
            if toks[i] in "MLQCZ":
                cmd = toks[i]
                i += 1
                if cmd == "Z":
                    continue
            n = {"M": 2, "L": 2, "Q": 4, "C": 6}[cmd]
            v = [float(t) for t in toks[i : i + n]]
            i += n
            end = (v[-2], v[-1])
            if cmd == "Q" and cur:
                for t in np.linspace(0, 1, 6)[1:]:
                    pts.append(
                        tuple((1 - t) ** 2 * np.array(cur) + 2 * (1 - t) * t * np.array(v[:2]) + t**2 * np.array(end))
                    )
            else:
                pts.append(end)
            cur = end
        if len(pts) >= 2:
            out.append((np.array(pts), width))
    return out


def _resample(pts, step):
    seg = np.hypot(*np.diff(pts, axis=0).T)
    cum = np.concatenate([[0], np.cumsum(seg)])
    if cum[-1] < step:
        return pts[[0, -1]], cum[-1]
    t = np.arange(0, cum[-1], step)
    t = np.append(t, cum[-1])
    return np.stack([np.interp(t, cum, pts[:, 0]), np.interp(t, cum, pts[:, 1])], 1), cum[-1]


def structure_check(svg_path, corner_deg=100, short_k=3.0):
    """「1本の線=1本のパス」になっているかの目安。件数は少ないほどよい(要確認の数)。"""
    paths = _parse_paths(open(svg_path, encoding="utf-8").read())
    if len(paths) < 2:
        return None
    sharp = short = revisit = 0
    ends = []
    for pts, w in paths:
        rs, length = _resample(pts, max(3.0, w * 1.5))
        if length < w * short_k:
            short += 1
        # 急な折れ曲がり(別々の線を1本につないだ疑い)
        v = np.diff(rs, axis=0)
        if len(v) >= 2:
            a, b = v[:-1], v[1:]
            cos = (a * b).sum(1) / (np.hypot(*a.T) * np.hypot(*b.T) + 1e-9)
            if (np.degrees(np.arccos(np.clip(cos, -1, 1))) > corner_deg).any():
                sharp += 1
        # 同じ場所を2度通る(離れた区間が近づく)
        step = max(3.0, w * 1.5)
        n = len(rs)
        gap = int(np.ceil(4 * w / step)) + 1
        hit = False
        for i in range(n):
            for j in range(i + gap, n):
                if i == 0 and j == n - 1:
                    continue  # 閉じた輪の継ぎ目
                if np.hypot(*(rs[i] - rs[j])) < w * 0.8:
                    hit = True
                    break
            if hit:
                break
        revisit += hit
        ends += [(pts[0], pts[1], w), (pts[-1], pts[-2], w)]
    # 切れすぎ: 近い2つの端が、ほぼ一直線につながる位置にある
    split = 0
    used = set()
    for i in range(len(ends)):
        for j in range(i + 1, len(ends)):
            if i in used or j in used or i // 2 == j // 2:
                continue
            (p, p2, w), (q, q2, _) = ends[i], ends[j]
            gapv = q - p
            dist = np.hypot(*gapv)
            if 1e-6 < dist < w * 3:
                u = (p - p2) / (np.hypot(*(p - p2)) + 1e-9)
                z = (q - q2) / (np.hypot(*(q - q2)) + 1e-9)
                if (u * z).sum() < -0.9 and (u * gapv / dist).sum() > 0.9:
                    split += 1
                    used |= {i, j}
    return {
        "急な折れ(要確認)": sharp,
        "極端に短いパス": short,
        "同じ所を2度通るパス": revisit,
        "切れすぎ疑い(端の対)": split,
    }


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
        from scipy.ndimage import binary_dilation

        # 1枚の重ね画像。一致=薄いグレー、取りこぼし=赤、余計=青(小さな差が見えるよう太らせる)
        img = np.full(A.shape + (3,), 255, np.uint8)
        img[A & B] = (190, 190, 190)
        miss, extra = A & ~B, ~A & B
        grow = lambda M: binary_dilation(M, iterations=1)
        img[grow(miss)] = (230, 20, 20)
        img[grow(extra)] = (20, 60, 240)
        ys, xs = np.nonzero(A | B)
        m = 20
        y0, y1 = max(0, ys.min() - m), min(A.shape[0], ys.max() + m)
        x0, x1 = max(0, xs.min() - m), min(A.shape[1], xs.max() + m)
        Image.fromarray(img[y0:y1, x0:x1]).save(diff_path)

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
    st = structure_check(a.svg)
    if st:
        print("-- 線の分け方(件数。少ないほどよい) --")
        for k, v in st.items():
            print(f"{k}: {v}")


if __name__ == "__main__":
    main()
