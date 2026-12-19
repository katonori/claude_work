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


def _skeleton_paths(skel):
    """骨格(1px幅)を、交点・端点の間の点列(1本の線=1本)に分解する。"""
    h, w = skel.shape
    pts = set(zip(*np.nonzero(skel)))
    nbrs = {}
    for y, x in pts:
        nbrs[(y, x)] = [
            (y + dy, x + dx)
            for dy in (-1, 0, 1)
            for dx in (-1, 0, 1)
            if (dy or dx) and (y + dy, x + dx) in pts
        ]
    nodes = {p for p, n in nbrs.items() if len(n) != 2}
    seen = set()  # 使った辺 (frozenset of 2 points)
    paths = []

    def walk(start, nxt):
        path = [start, nxt]
        seen.add(frozenset((start, nxt)))
        prev, cur = start, nxt
        while cur not in nodes:
            cands = [n for n in nbrs[cur] if n != prev and frozenset((cur, n)) not in seen]
            if not cands:
                break
            n = cands[0]
            seen.add(frozenset((cur, n)))
            path.append(n)
            prev, cur = cur, n
        return path

    for s in nodes:
        for n in nbrs[s]:
            if frozenset((s, n)) not in seen:
                paths.append(walk(s, n))
    # 閉じた輪(交点も端点もない)
    for p in pts:
        if any(frozenset((p, n)) not in seen for n in nbrs[p]):
            n = next(n for n in nbrs[p] if frozenset((p, n)) not in seen)
            paths.append(walk(p, n))
    return paths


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


def _merge_and_prune(paths, prune_len):
    """短い枝(ひげ)を落とし、交点で2本だけが出会う所は1本につなぐ。"""
    from collections import Counter

    def ends_count(ps):
        c = Counter()
        for p in ps:
            c[p[0]] += 1
            c[p[-1]] += 1
        return c

    for _ in range(2):
        c = ends_count(paths)
        keep = []
        for p in paths:
            free_a, free_b = c[p[0]] == 1, c[p[-1]] == 1
            if len(p) < prune_len and (free_a != free_b) and p[0] != p[-1]:
                continue  # 片端が自由端、もう片端が交点の短い枝
            keep.append(p)
        paths = keep
    # 端点が2本だけ出会う所を連結
    changed = True
    while changed:
        changed = False
        at = {}
        for i, p in enumerate(paths):
            for e in {p[0], p[-1]}:
                at.setdefault(e, []).append(i)
        for e, idx in at.items():
            if len(idx) == 2 and idx[0] != idx[1]:
                p, q = paths[idx[0]], paths[idx[1]]
                if p[-1] != e:
                    p = p[::-1]
                if q[0] != e:
                    q = q[::-1]
                paths = [x for k, x in enumerate(paths) if k not in idx] + [p + q[1:]]
                changed = True
                break
    return paths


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
    raw = [p for p in _skeleton_paths(skel) if len(p) >= min_len * scale]
    raw = _merge_and_prune(raw, prune_len=max(4, gw * 1.5))
    out = []
    for p in raw:
        yx = np.array(p, dtype=float)
        width = stroke if stroke else float(np.median(dt[tuple(np.array(p).T)])) * 2 / scale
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
