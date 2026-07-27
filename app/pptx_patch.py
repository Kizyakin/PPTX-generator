from __future__ import annotations

import io
import re
import shutil
import zipfile
from pathlib import Path

from lxml import etree
from PIL import Image, ImageDraw

A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/package/2006/relationships"


def _cover_resize(src: Path, size: tuple[int, int]) -> bytes:
    im = Image.open(src).convert("RGB")
    sw, sh = im.size
    tw, th = size
    scale = max(tw / sw, th / sh)
    nw, nh = int(sw * scale), int(sh * scale)
    im = im.resize((nw, nh), Image.Resampling.LANCZOS)
    left = (nw - tw) // 2
    top = (nh - th) // 2
    im = im.crop((left, top, left + tw, top + th))
    buf = io.BytesIO()
    im.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def _contain_logo(src: Path, size: tuple[int, int]) -> bytes:
    """Normalize logo to the exact transparent canvas used by Layout 1."""
    im = Image.open(src).convert("RGBA")
    bbox = im.getbbox()
    if bbox:
        im = im.crop(bbox)
    tw, th = size
    margin = 12
    scale = min((tw - margin*2) / max(1, im.width), (th - margin*2) / max(1, im.height))
    im = im.resize((max(1, int(im.width*scale)), max(1, int(im.height*scale))), Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", size, (255,255,255,0))
    canvas.alpha_composite(im, ((tw-im.width)//2, (th-im.height)//2))
    buf = io.BytesIO()
    canvas.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def _palette_strip(colors: list[str], size: tuple[int,int] = (359,64)) -> bytes:
    canvas = Image.new("RGBA", size, (255,255,255,0))
    d = ImageDraw.Draw(canvas)
    n = 6
    diameter = min(52, size[1]-4)
    gap = (size[0] - n*diameter) / (n-1)
    y = (size[1]-diameter)//2
    x = 0.0
    for hx in colors[:6]:
        d.ellipse((round(x), y, round(x)+diameter, y+diameter), fill=hx)
        x += diameter + gap
    buf = io.BytesIO()
    canvas.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def _patch_theme(xml: bytes, colors: list[str]) -> bytes:
    root = etree.fromstring(xml)
    ns = {"a": A_NS}
    for i, hx in enumerate(colors[:6], start=1):
        nodes = root.xpath(f".//a:clrScheme/a:accent{i}/*", namespaces=ns)
        if nodes:
            node = nodes[0]
            node.set("val", hx.lstrip("#").upper())
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone="yes")


def _patch_layout14_rels(xml: bytes) -> bytes:
    root = etree.fromstring(xml)
    for rel in root:
        if rel.get("Id") == "rId2" and rel.get("Type", "").endswith("/image"):
            rel.set("Target", "../media/generated_closing.png")
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone="yes")


def build_pptx(
    base_template: Path,
    output: Path,
    palette: list[str],
    logo_png: Path,
    opening: Path,
    divider: Path,
    closing: Path,
) -> Path:
    replacements: dict[str, bytes] = {
        "ppt/theme/theme1.xml": None,  # type: ignore[dict-item]
        "ppt/media/image1.png": _palette_strip(palette),
        "ppt/media/image2.png": _cover_resize(opening, (1672, 941)),
        "ppt/media/image3.png": _contain_logo(logo_png, (1077, 249)),
        "ppt/media/image10.png": _cover_resize(divider, (1672, 941)),
        "ppt/slideLayouts/_rels/slideLayout14.xml.rels": None,  # type: ignore[dict-item]
    }

    with zipfile.ZipFile(base_template, "r") as zin:
        replacements["ppt/theme/theme1.xml"] = _patch_theme(zin.read("ppt/theme/theme1.xml"), palette)
        replacements["ppt/slideLayouts/_rels/slideLayout14.xml.rels"] = _patch_layout14_rels(
            zin.read("ppt/slideLayouts/_rels/slideLayout14.xml.rels")
        )
        closing_bytes = _cover_resize(closing, (1672, 941))

        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                if item.filename == "ppt/media/generated_closing.png":
                    continue
                data = replacements.get(item.filename)
                if data is None and item.filename not in replacements:
                    data = zin.read(item.filename)
                elif data is None:
                    data = zin.read(item.filename)
                zout.writestr(item, data)
            zout.writestr("ppt/media/generated_closing.png", closing_bytes)
    return output
