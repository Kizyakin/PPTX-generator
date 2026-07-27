from __future__ import annotations

import colorsys
import io
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup
from PIL import Image

HEX_RE = re.compile(r"#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{3})(?![0-9a-fA-F])")

@dataclass(frozen=True)
class Candidate:
    hex: str
    weight: float
    source: str


def _norm_hex(value: str) -> str:
    value = value.strip().lstrip("#")
    if len(value) == 3:
        value = "".join(c * 2 for c in value)
    return "#" + value.upper()


def _rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return tuple(int(h[i:i+2], 16) for i in (0, 2, 4))


def _hls(hex_color: str) -> tuple[float, float, float]:
    r, g, b = [v / 255 for v in _rgb(hex_color)]
    return colorsys.rgb_to_hls(r, g, b)


def _is_near_white(hex_color: str) -> bool:
    r, g, b = _rgb(hex_color)
    return min(r, g, b) >= 238 or (sum((255-v) ** 2 for v in (r, g, b)) ** 0.5 < 35)


def _distance(a: str, b: str) -> float:
    ar, ag, ab = _rgb(a)
    br, bg, bb = _rgb(b)
    return ((ar-br)**2 + (ag-bg)**2 + (ab-bb)**2) ** 0.5


def image_candidates(path: Path, source: str, weight: float, limit: int = 10) -> list[Candidate]:
    try:
        im = Image.open(path).convert("RGB")
        im.thumbnail((420, 420))
        q = im.quantize(colors=24, method=Image.Quantize.MEDIANCUT)
        pal = q.getpalette() or []
        counts = q.getcolors() or []
        counts.sort(reverse=True)
        total = max(1, sum(c for c, _ in counts))
        out: list[Candidate] = []
        for count, idx in counts:
            rgb = tuple(pal[idx*3:idx*3+3])
            hx = "#%02X%02X%02X" % rgb
            if _is_near_white(hx):
                continue
            # Tiny colors are usually anti-aliasing/noise.
            if count / total < 0.012:
                continue
            out.append(Candidate(hx, weight * (0.45 + count / total), source))
            if len(out) >= limit:
                break
        return out
    except Exception:
        return []


def website_candidates(url: str, timeout: float = 10.0) -> tuple[list[Candidate], str]:
    """Extract CSS/HTML colors. Website gets the highest weighting by design."""
    candidates: list[Candidate] = []
    summary = ""
    try:
        headers = {"User-Agent": "Mozilla/5.0 MilestoneTemplateGenerator/0.1"}
        with httpx.Client(timeout=timeout, follow_redirects=True, headers=headers) as client:
            r = client.get(url)
            r.raise_for_status()
            html = r.text
            soup = BeautifulSoup(html, "html.parser")
            title = soup.title.get_text(" ", strip=True) if soup.title else ""
            desc = ""
            meta = soup.find("meta", attrs={"name": re.compile("description", re.I)})
            if meta and meta.get("content"):
                desc = meta["content"].strip()
            summary = " | ".join(x for x in [title, desc] if x)[:1200]

            blobs = [html]
            for link in soup.find_all("link", rel=lambda v: v and "stylesheet" in str(v).lower())[:8]:
                href = link.get("href")
                if not href:
                    continue
                try:
                    css = client.get(urljoin(str(r.url), href)).text
                    blobs.append(css[:500_000])
                except Exception:
                    pass

        freq: dict[str, int] = {}
        for blob in blobs:
            for m in HEX_RE.findall(blob):
                hx = _norm_hex(m)
                if _is_near_white(hx):
                    continue
                freq[hx] = freq.get(hx, 0) + 1
        for hx, count in sorted(freq.items(), key=lambda kv: kv[1], reverse=True)[:35]:
            candidates.append(Candidate(hx, 4.0 + min(count, 50) / 20, "website"))
    except Exception:
        pass
    return candidates, summary


def _dedupe_rank(candidates: Iterable[Candidate]) -> list[Candidate]:
    merged: dict[str, Candidate] = {}
    for c in candidates:
        old = merged.get(c.hex)
        if not old or c.weight > old.weight:
            merged[c.hex] = c
    ranked = sorted(merged.values(), key=lambda x: x.weight, reverse=True)
    out: list[Candidate] = []
    for c in ranked:
        if _is_near_white(c.hex):
            continue
        if all(_distance(c.hex, x.hex) >= 42 for x in out):
            out.append(c)
    return out


def choose_palette(candidates: Iterable[Candidate]) -> list[str]:
    """Return exactly 6 colors: 2 neutrals first, then 4 accents.

    We deliberately keep the slots stable because they map to PowerPoint Accent1..6.
    """
    ranked = _dedupe_rank(candidates)
    neutrals: list[str] = []
    accents: list[str] = []

    for c in ranked:
        _, light, sat = _hls(c.hex)
        if sat < 0.20:
            if 0.06 < light < 0.90 and len(neutrals) < 2:
                neutrals.append(c.hex)
        else:
            if 0.08 < light < 0.92 and len(accents) < 4:
                accents.append(c.hex)

    neutral_fallback = ["#343638", "#B8BBBD", "#6E7174", "#D4D0C8"]
    accent_fallback = ["#00B8A8", "#189BC7", "#A14C93", "#E59B3A", "#5178D0"]

    for hx in neutral_fallback:
        if len(neutrals) >= 2:
            break
        if not _is_near_white(hx) and all(_distance(hx, x) >= 30 for x in neutrals):
            neutrals.append(hx)
    for hx in accent_fallback:
        if len(accents) >= 4:
            break
        if all(_distance(hx, x) >= 30 for x in accents):
            accents.append(hx)

    # dark neutral first, lighter neutral second
    neutrals = sorted(neutrals[:2], key=lambda h: _hls(h)[1])
    return (neutrals + accents[:4])[:6]
