from __future__ import annotations

from pathlib import Path
from PIL import Image
from pptx import Presentation
from pptx.util import Inches
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE

SLIDE_W = Inches(13.333333)
SLIDE_H = Inches(7.5)


def _hex_rgb(value: str) -> RGBColor:
    h = value.lstrip('#')
    return RGBColor(int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _luma(value: str) -> float:
    h = value.lstrip('#')
    r, g, b = (int(h[i:i+2], 16) for i in (0, 2, 4))
    return 0.2126*r + 0.7152*g + 0.0722*b


def _add_cover(slide, image_path: Path):
    slide.shapes.add_picture(str(image_path), 0, 0, width=SLIDE_W, height=SLIDE_H)


def _add_logo(slide, logo_path: Path, x: float, y: float, max_w: float, max_h: float):
    im = Image.open(logo_path)
    w, h = im.size
    ratio = min(max_w / w, max_h / h)
    slide.shapes.add_picture(str(logo_path), Inches(x), Inches(y), width=Inches(w*ratio), height=Inches(h*ratio))


def build_production_brief_pptx(
    output: Path,
    palette: list[str],
    brand_logo: Path,
    milestone_dark: Path,
    opening: Path,
    content_a: Path,
    content_b: Path,
    divider: Path,
    closing: Path,
) -> Path:
    prs = Presentation()
    prs.slide_width = SLIDE_W
    prs.slide_height = SLIDE_H
    blank = prs.slide_layouts[6]

    # 1. Visible master / design-system slide.
    slide = prs.slides.add_slide(blank)
    bg = slide.background.fill
    bg.solid()
    bg.fore_color.rgb = RGBColor(247, 247, 244)
    _add_logo(slide, milestone_dark, 0.72, 0.62, 2.7, 1.35)

    circle_d = 0.72
    start_x = 0.78
    gap = 0.24
    y = 5.68
    for i, color in enumerate(palette[:6]):
        x = start_x + i * (circle_d + gap)
        shape = slide.shapes.add_shape(MSO_SHAPE.OVAL, Inches(x), Inches(y), Inches(circle_d), Inches(circle_d))
        shape.fill.solid()
        shape.fill.fore_color.rgb = _hex_rgb(color)
        shape.line.fill.background()

    # 2. Opening — brand logo over generated key visual.
    slide = prs.slides.add_slide(blank)
    _add_cover(slide, opening)
    _add_logo(slide, brand_logo, 0.72, 0.62, 2.55, 1.05)

    # 3–4. Two content layouts, deliberately logo-free.
    slide = prs.slides.add_slide(blank)
    _add_cover(slide, content_a)

    slide = prs.slides.add_slide(blank)
    _add_cover(slide, content_b)

    # 5. Divider — logo plus branded environment.
    slide = prs.slides.add_slide(blank)
    _add_cover(slide, divider)
    _add_logo(slide, brand_logo, 0.72, 0.62, 2.3, 0.95)

    # 6. Closing — centered brand logo, with contrast backing only if needed.
    slide = prs.slides.add_slide(blank)
    _add_cover(slide, closing)
    _add_logo(slide, brand_logo, 5.0, 3.0, 3.35, 1.45)

    prs.save(output)
    return output
