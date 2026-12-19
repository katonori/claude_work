#!/usr/bin/env python3
"""画像 → 線画PNG(Nano Banana) → 中心線トレースSVG

使い方:
  python lineart.py run    入力画像.jpg 出力.svg      # 画像から線画PNGを作ってSVG化
  python lineart.py run    --prompt "座っている猫" 出力.svg  # 文章から作る
  python lineart.py generate 入力画像.jpg 線画.png     # 線画PNGだけ作る
  python lineart.py trace  線画.png 出力.svg           # PNG→SVGだけ(APIキー不要)

APIキーは環境変数 GEMINI_API_KEY から読みます。
"""
import argparse
import os
import sys

import numpy as np
from PIL import Image

MODEL = os.environ.get("NANO_BANANA_MODEL", "gemini-nano-banana-3")
PROMPT_IMAGE = (
    "Redraw this image as a line drawing: pure black lines of uniform thickness "
    "on a plain white background. Lines only: no shading, no fill, no gray, no color, "
    "no text. Keep the composition and shapes of the original."
)
PROMPT_TEXT = (
    "A line drawing of: {subject}. Pure black lines of uniform thickness on a plain "
    "white background. Lines only: no shading, no fill, no gray, no color, no text."
)


def generate(src, prompt_text, out_png):
    from google import genai

    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        sys.exit("GEMINI_API_KEY が設定されていません")
    client = genai.Client(api_key=key)
    if src:
        contents = [Image.open(src), PROMPT_IMAGE]
    else:
        contents = PROMPT_TEXT.format(subject=prompt_text)
    resp = client.models.generate_content(model=MODEL, contents=contents)
    for part in resp.candidates[0].content.parts:
        if part.inline_data:
            with open(out_png, "wb") as f:
                f.write(part.inline_data.data)
            print(f"線画PNG: {out_png}")
            return
    sys.exit("画像が返ってきませんでした: " + (resp.text or ""))


def _skeleton_graph(skel):
    """骨格を「交点クラスタ」と「その間の線(チェーン)」に分ける。

    戻り値: (chains, node_xy)
      chains: [(点列[(y,x)...], 始点ノードid or None, 終点ノードid or None)]
      node_xy: {ノードid: (y, x)}  交点クラスタの重心
    """
    from scipy.ndimage import convolve, label

    k = np.ones((3, 3), int)
    k[1, 1] = 0
    deg = convolve(skel.astype(int), k, mode="constant") * skel
    junc = skel & (deg >= 3)
    jl, nj = label(junc, structure=np.ones((3, 3)))
    node_xy = {i: tuple(np.argwhere(jl == i).mean(0)) for i in range(1, nj + 1)}
    rest = skel & ~junc
    cl, nc = label(rest, structure=np.ones((3, 3)))
    # 交点クラスタに隣接するノードid を引く
    jpad = np.pad(jl, 1)

    def touching(y, x):
        win = jpad[y : y + 3, x : x + 3]
        return set(win[win > 0].tolist())

    chains = []
    for ci in range(1, nc + 1):
        pts = set(map(tuple, np.argwhere(cl == ci)))
        nb = {
            p: [
                (p[0] + dy, p[1] + dx)
                for dy in (-1, 0, 1)
                for dx in (-1, 0, 1)
                if (dy or dx) and (p[0] + dy, p[1] + dx) in pts
            ]
            for p in pts
        }
        ends = [p for p in pts if len(nb[p]) <= 1]
        start = ends[0] if ends else next(iter(pts))
        order, seen, cur = [start], {start}, start
        while True:
            nxt = [n for n in nb[cur] if n not in seen]
            if not nxt:
                break
            # 8近傍で複数候補がある場合は4近傍を優先
            nxt.sort(key=lambda n: abs(n[0] - cur[0]) + abs(n[1] - cur[1]))
            cur = nxt[0]
            seen.add(cur)
            order.append(cur)
        closed = not ends
        na = nbv = None
        if not closed:
            ta, tb = touching(*order[0]), touching(*order[-1])
            na = min(ta) if ta else None
            nbv = min(tb) if tb else None
        chains.append((order, na, nbv, closed))
    return chains, node_xy


def _smooth_d(pts):
    """点列をなめらかな2次ベジェのpath dにする(中点を通る方式)。"""
    if len(pts) == 2:
        return f"M{pts[0][0]:.1f} {pts[0][1]:.1f}L{pts[1][0]:.1f} {pts[1][1]:.1f}"
    d = [f"M{pts[0][0]:.1f} {pts[0][1]:.1f}"]
    for i in range(1, len(pts) - 1):
        mx = (pts[i][0] + pts[i + 1][0]) / 2
        my = (pts[i][1] + pts[i + 1][1]) / 2
        d.append(f"Q{pts[i][0]:.1f} {pts[i][1]:.1f} {mx:.1f} {my:.1f}")
    d.append(f"L{pts[-1][0]:.1f} {pts[-1][1]:.1f}")
    return "".join(d)


def _build_paths(chains, node_xy, prune_len, straight_deg=140):
    """短い枝を落とし、交点では「ほぼ真っすぐ続く」線同士だけをつなぐ。"""
    import math

    # 各チェーンを (点列[(y,x)float], 始ノード, 終ノード) にし、端を交点の重心まで延ばす
    items = []
    for order, na, nb, closed in chains:
        pts = [(float(y), float(x)) for y, x in order]
        if closed:
            pts.append(pts[0])
        if na is not None:
            pts.insert(0, node_xy[na])
        if nb is not None:
            pts.append(node_xy[nb])
        items.append([pts, na, nb])

    # 短い枝(片端が自由端、もう片端が交点)を落とす。2回繰り返す
    for _ in range(2):
        items = [
            it
            for it in items
            if not (len(it[0]) < prune_len and (it[1] is None) != (it[2] is None))
        ]

    def tangent(pts, at_start):
        n = min(len(pts) - 1, 6)
        p0, p1 = (pts[0], pts[n]) if at_start else (pts[-1], pts[-1 - n])
        v = (p1[0] - p0[0], p1[1] - p0[1])
        L = math.hypot(*v) or 1
        return (v[0] / L, v[1] / L)

    # ノードごとに、端を集めて「いちばん真っすぐ」な組み合わせからつなぐ
    changed = True
    while changed:
        changed = False
        by_node = {}
        for i, it in enumerate(items):
            for side, nid in ((0, it[1]), (1, it[2])):
                if nid is not None:
                    by_node.setdefault(nid, []).append((i, side))
        for nid, ends in by_node.items():
            best = None
            for ai in range(len(ends)):
                for bi in range(ai + 1, len(ends)):
                    (i, si), (j, sj) = ends[ai], ends[bi]
                    if i == j:
                        continue
                    ta = tangent(items[i][0], si == 0)
                    tb = tangent(items[j][0], sj == 0)
                    ang = math.degrees(math.acos(max(-1, min(1, -(ta[0] * tb[0] + ta[1] * tb[1])))))
                    # ang=0 なら完全な直進
                    if 180 - ang >= straight_deg or len(ends) == 2 and 180 - ang >= 100:
                        score = ang
                        if best is None or score < best[0]:
                            best = (score, i, si, j, sj)
            if best:
                _, i, si, j, sj = best
                pi, ni_a, ni_b = items[i]
                pj, nj_a, nj_b = items[j]
                # i を「終端がnid」、j を「始端がnid」に向きをそろえる
                if si == 0:
                    pi, ni_a, ni_b = pi[::-1], ni_b, ni_a
                if sj == 1:
                    pj, nj_a, nj_b = pj[::-1], nj_b, nj_a
                merged = [pi + pj[1:], ni_a, nj_b]
                items = [it for k, it in enumerate(items) if k not in (i, j)] + [merged]
                changed = True
                break
    return [it[0] for it in items]


def trace(png, out_svg, threshold=128, tol=0.6, min_len=6, stroke=None, invert=False, scale=2):
    """中心線トレース。1本の線=1パス。線幅はパスごとに元画像から測る。"""
    from scipy.ndimage import distance_transform_edt
    from skimage.measure import approximate_polygon
    from skimage.morphology import skeletonize

    im = Image.open(png).convert("L")
    w, h = im.size
    if scale > 1:  # 拡大して滑らかに二値化 → 骨格の位置精度が上がる
        im = im.resize((w * scale, h * scale), Image.BICUBIC)
    gray = np.array(im)
    mask = gray > (255 - threshold) if invert else gray < threshold
    skel = skeletonize(mask)
    dt = distance_transform_edt(mask)
    gw = np.median(dt[skel]) * 2 if skel.any() else 2
    chains, node_xy = _skeleton_graph(skel)
    chains = [c for c in chains if len(c[0]) >= min_len * scale or c[1] is not None or c[2] is not None]
    raw = _build_paths(chains, node_xy, prune_len=max(4, gw * 1.5))
    out = []
    for p in raw:
        yx = np.array(p, dtype=float)
        idx = np.clip(np.round(yx).astype(int), 0, np.array(dt.shape) - 1)
        width = stroke if stroke else float(np.median(dt[idx[:, 0], idx[:, 1]])) * 2 / scale
        xy = np.stack([yx[:, 1], yx[:, 0]], 1) / scale + 0.5 / scale
        xy = approximate_polygon(xy, tolerance=tol)
        out.append((_smooth_d(xy), max(0.5, width)))
    body = "\n".join(f'<path d="{d}" stroke-width="{wd:.2f}"/>' for d, wd in out)
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">\n'
        f'<rect width="100%" height="100%" fill="#fff"/>\n'
        f'<g fill="none" stroke="#000" stroke-linecap="round" stroke-linejoin="round">\n'
        f"{body}\n</g>\n</svg>\n"
    )
    with open(out_svg, "w") as f:
        f.write(svg)
    print(f"SVG(中心線): {out_svg} (パス {len(out)} 本)")


def trace_fill(png, out_svg, threshold=128, invert=False, turdsize=2, alphamax=1.0, opttol=0.2):
    """線の輪郭を塗りつぶしパスでトレース(見た目は元のPNGにほぼ一致)。"""
    import potrace

    gray = np.array(Image.open(png).convert("L"))
    h, w = gray.shape
    mask = gray > (255 - threshold) if invert else gray < threshold
    plist = potrace.Bitmap(~mask).trace(turdsize=turdsize, alphamax=alphamax, opttolerance=opttol)
    parts = []
    for curve in plist:
        sp = curve.start_point
        d = [f"M{sp.x:.2f} {sp.y:.2f}"]
        for seg in curve.segments:
            if seg.is_corner:
                d.append(f"L{seg.c.x:.2f} {seg.c.y:.2f}L{seg.end_point.x:.2f} {seg.end_point.y:.2f}")
            else:
                d.append(f"C{seg.c1.x:.2f} {seg.c1.y:.2f} {seg.c2.x:.2f} {seg.c2.y:.2f} {seg.end_point.x:.2f} {seg.end_point.y:.2f}")
        parts.append("".join(d) + "Z")
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">\n'
        f'<rect width="100%" height="100%" fill="#fff"/>\n'
        f'<path fill="#000" fill-rule="evenodd" d="{"".join(parts)}"/>\n</svg>\n'
    )
    with open(out_svg, "w") as f:
        f.write(svg)
    print(f"SVG(塗り): {out_svg} (輪郭 {len(parts)} 個)")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add_trace_opts(s):
        s.add_argument("--threshold", type=int, default=128)
        s.add_argument("--tol", type=float, default=0.6, help="簡略化の許容誤差(px)")
        s.add_argument("--stroke", type=float, help="線幅(省略時は自動)")
        s.add_argument("--mode", choices=["fill", "center"], default="fill", help="fill=見た目そのまま(塗り) / center=中心線(1本=1パス)")
        s.add_argument("--invert", action="store_true", help="黒地に白線のマスク画像を使う")

    def add_gen_opts(s):
        s.add_argument("--prompt", help="入力画像の代わりに文章から作る")

    r = sub.add_parser("run", help="画像→線画PNG→SVG")
    r.add_argument("input", nargs="?", help="入力画像 (--prompt を使うなら省略)")
    r.add_argument("output", help="出力SVG")
    r.add_argument("--keep-png", help="中間の線画PNGの保存先")
    add_gen_opts(r)
    add_trace_opts(r)

    g = sub.add_parser("generate", help="線画PNGだけ作る")
    g.add_argument("input", nargs="?")
    g.add_argument("output", help="出力PNG")
    add_gen_opts(g)

    t = sub.add_parser("trace", help="PNG→SVG (APIキー不要)")
    t.add_argument("input")
    t.add_argument("output")
    add_trace_opts(t)

    a = ap.parse_args()
    if a.cmd in ("run", "generate") and not (a.input or a.prompt):
        ap.error("入力画像か --prompt が必要です")
    if a.cmd == "generate":
        generate(a.input, a.prompt, a.output)
    elif a.cmd == "trace":
        (trace_fill(a.input, a.output, a.threshold, a.invert) if a.mode == "fill"
         else trace(a.input, a.output, a.threshold, a.tol, stroke=a.stroke, invert=a.invert))
    else:
        png = a.keep_png or os.path.splitext(a.output)[0] + "_lineart.png"
        generate(a.input, a.prompt, png)
        (trace_fill(png, a.output, a.threshold, a.invert) if a.mode == "fill"
         else trace(png, a.output, a.threshold, a.tol, stroke=a.stroke, invert=a.invert))


if __name__ == "__main__":
    main()
