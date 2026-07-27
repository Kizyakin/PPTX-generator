from __future__ import annotations

from collections import deque
from pathlib import Path

from PIL import Image, ImageFilter, ImageStat


def _rgb_distance(a: tuple[int, int, int], b: tuple[int, int, int]) -> float:
    return ((a[0]-b[0])**2 + (a[1]-b[1])**2 + (a[2]-b[2])**2) ** 0.5


def _estimate_background(im: Image.Image) -> tuple[int, int, int]:
    """Estimate a flat-ish background from a thin border around the opaque content."""
    rgb = im.convert("RGB")
    w, h = rgb.size
    border = max(1, min(w, h) // 40)
    samples = []
    samples.extend(rgb.crop((0, 0, w, border)).getdata())
    samples.extend(rgb.crop((0, h-border, w, h)).getdata())
    samples.extend(rgb.crop((0, 0, border, h)).getdata())
    samples.extend(rgb.crop((w-border, 0, w, h)).getdata())
    # Median is more robust than mean against dark logo strokes touching an edge.
    samples = list(samples)
    if not samples:
        return (255, 255, 255)
    rs = sorted(p[0] for p in samples); gs = sorted(p[1] for p in samples); bs = sorted(p[2] for p in samples)
    m = len(samples)//2
    return (rs[m], gs[m], bs[m])


def clean_logo_background(src: Path, dst: Path, threshold: float = 52.0) -> Path:
    """Remove a connected, near-uniform logo background and preserve internal light details.

    Only pixels connected to the outside border are removed. This avoids deleting white
    letters/details *inside* a logo. Existing transparency is preserved.
    """
    im = Image.open(src).convert("RGBA")
    alpha_bbox = im.getchannel("A").getbbox()
    if alpha_bbox:
        im = im.crop(alpha_bbox)

    # If the cropped image already has meaningful transparency, preserve it and only trim.
    alpha = im.getchannel("A")
    extrema = alpha.getextrema()
    transparent_ratio = sum(1 for a in alpha.getdata() if a < 245) / max(1, im.width * im.height)
    if extrema[0] < 10 and transparent_ratio > 0.03:
        out = im
    else:
        bg = _estimate_background(im)
        px = im.load(); w, h = im.size
        visited = bytearray(w*h)
        mask = Image.new("L", (w,h), 255)
        mp = mask.load()
        q: deque[tuple[int,int]] = deque()
        for x in range(w): q.append((x,0)); q.append((x,h-1))
        for y in range(h): q.append((0,y)); q.append((w-1,y))
        while q:
            x,y = q.popleft(); idx=y*w+x
            if visited[idx]: continue
            visited[idx]=1
            r,g,b,a = px[x,y]
            # Transparent pixels and pixels close to estimated border color count as background.
            if a < 16 or _rgb_distance((r,g,b), bg) <= threshold:
                mp[x,y]=0
                if x>0: q.append((x-1,y))
                if x+1<w: q.append((x+1,y))
                if y>0: q.append((x,y-1))
                if y+1<h: q.append((x,y+1))
        # Slight feather prevents a hard white halo on colored slide backgrounds.
        mask = mask.filter(ImageFilter.GaussianBlur(radius=max(0.7, min(w,h)/700)))
        original_alpha = im.getchannel("A")
        # Multiply masks, don't replace existing alpha.
        import PIL.ImageChops
        final_alpha = PIL.ImageChops.multiply(original_alpha, mask)
        out = im.copy(); out.putalpha(final_alpha)

    bbox = out.getbbox()
    if bbox:
        out = out.crop(bbox)
    dst.parent.mkdir(parents=True, exist_ok=True)
    out.save(dst, "PNG", optimize=True)
    return dst
