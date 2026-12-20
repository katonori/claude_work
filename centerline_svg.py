#!/usr/bin/env python3
import warnings; warnings.filterwarnings("ignore")
"""画像 -> 中心線トレース -> SVG (1本の線 = 1本のstrokeパス)。

細い線: 骨格化して stroke パスにする。
太い黒ベタ(髪など): 骨格化すると潰れるので、Potrace で塗りつぶしにする。
使い方: python centerline_svg.py input/x.jpg out/x_center.svg
"""
import argparse
import numpy as np
import potrace
from PIL import Image
from scipy import ndimage as ndi
from skimage.morphology import skeletonize, disk, binary_opening, binary_dilation, remove_small_objects
from skimage.measure import approximate_polygon

from trace_svg import line_mask, to_svg

NB = [(-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)]


def neighbors(sk, y, x):
    h, w = sk.shape
    return [(y + dy, x + dx) for dy, dx in NB
            if 0 <= y + dy < h and 0 <= x + dx < w and sk[y + dy, x + dx]]


def trace_paths(sk):
    """骨格を、端点/分岐点で区切ったピクセル列(パス)に分解する。"""
    deg = ndi.convolve(sk.astype(int), np.ones((3, 3), int), mode="constant") - 1
    deg = np.where(sk, deg, 0)
    nodes = {(y, x) for y, x in zip(*np.nonzero(sk)) if deg[y, x] != 2}
    seen = set()  # 使用済みの辺 (a,b)
    paths = []

    def walk(start, nxt):
        path = [start, nxt]
        seen.add((start, nxt)); seen.add((nxt, start))
        prev, cur = start, nxt
        while cur not in nodes:
            cand = [n for n in neighbors(sk, *cur) if n != prev and (cur, n) not in seen]
            if not cand:
                break
            n = cand[0]
            seen.add((cur, n)); seen.add((n, cur))
            path.append(n); prev, cur = cur, n
        return path

    for s in nodes:
        for n in neighbors(sk, *s):
            if (s, n) not in seen:
                paths.append(walk(s, n))
    # 節点を持たない閉ループ
    covered = {p for path in paths for p in path}
    for y, x in zip(*np.nonzero(sk)):
        if (y, x) not in covered:
            ns = neighbors(sk, y, x)
            if ns:
                path = walk((y, x), ns[0])
                covered.update(path)
                paths.append(path)
    return paths, deg


def prune_spurs(paths, deg, min_len):
    """短い枝(端点->分岐点)のヒゲを除く。"""
    out = []
    for p in paths:
        ends = (deg[p[0]] == 1) + (deg[p[-1]] == 1)
        if ends == 1 and len(p) < min_len:
            continue
        out.append(p)
    return out


def smooth_d(pts, closed):
    """点列を Catmull-Rom -> 3次ベジェ のSVGパス文字列にする。"""
    P = np.asarray(pts, float)
    n = len(P)
    if n == 2:
        return f"M{P[0,0]:.1f},{P[0,1]:.1f}L{P[1,0]:.1f},{P[1,1]:.1f}"
    d = [f"M{P[0,0]:.1f},{P[0,1]:.1f}"]
    rng = range(n) if closed else range(n - 1)
    for i in rng:
        p0 = P[(i - 1) % n] if (closed or i > 0) else P[i]
        p1, p2 = P[i], P[(i + 1) % n]
        p3 = P[(i + 2) % n] if (closed or i + 2 < n) else p2
        c1 = p1 + (p2 - p0) / 6
        c2 = p2 - (p3 - p1) / 6
        d.append(f"C{c1[0]:.1f},{c1[1]:.1f} {c2[0]:.1f},{c2[1]:.1f} {p2[0]:.1f},{p2[1]:.1f}")
    return "".join(d) + ("Z" if closed else "")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("src"); ap.add_argument("dst")
    ap.add_argument("--threshold", type=int, default=90)
    ap.add_argument("--blob-radius", type=int, default=5, help="これ以上太い黒ベタは塗りつぶし扱い")
    ap.add_argument("--spur", type=int, default=8, help="これより短い枝を除去(px)")
    ap.add_argument("--tol", type=float, default=1.2, help="パス単純化の許容誤差(px)")
    ap.add_argument("--min-len", type=int, default=6, help="これより短い線は捨てる(px)")
    a = ap.parse_args()

    mask, (w, h) = line_mask(a.src, a.threshold)
    mask = remove_small_objects(mask, 6)
    blob = binary_opening(mask, disk(a.blob_radius))
    blob = remove_small_objects(blob, 4 * a.blob_radius ** 2)
    thin = mask & ~binary_dilation(blob, disk(1))
    thin = remove_small_objects(thin, a.min_len)

    sk = skeletonize(thin)
    dist = ndi.distance_transform_edt(thin)
    width = float(np.median(dist[sk])) * 2 if sk.any() else 2.0

    paths, deg = trace_paths(sk)
    paths = prune_spurs(paths, deg, a.spur)
    paths = [p for p in paths if len(p) >= a.min_len]

    d_all = []
    for p in paths:
        pts = np.array([(x, y) for y, x in p], float)
        closed = len(p) > 3 and p[0] == p[-1]
        if not closed and len(p) > 3 and max(abs(p[0][0] - p[-1][0]), abs(p[0][1] - p[-1][1])) <= 1 \
                and deg[p[0]] == 2:
            closed = True
        pts = approximate_polygon(pts, a.tol)
        if len(pts) >= 2:
            d_all.append(smooth_d(pts, closed and len(pts) > 2))

    fill_svg, nfill = to_svg(blob, (w, h), 20, 1.0, 0.4)
    fill_path = fill_svg.split(' d="')[1].split('"')[0] if nfill else ""
    strokes = "".join(f'<path d="{d}"/>' for d in d_all)
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">'
           f'<rect width="100%" height="100%" fill="#fff"/>'
           f'<path d="{fill_path}" fill="#000" fill-rule="evenodd"/>'
           f'<g fill="none" stroke="#000" stroke-width="{width:.2f}" stroke-linecap="round" stroke-linejoin="round">'
           f'{strokes}</g></svg>')
    open(a.dst, "w").write(svg)
    print(f"{a.dst}: 線{len(d_all)}本 + 塗り{nfill}個, 線幅{width:.2f}px, {len(svg)//1024}KB")


if __name__ == "__main__":
    main()
