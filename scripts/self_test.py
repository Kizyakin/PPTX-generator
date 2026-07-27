"""Offline smoke test for the PowerPoint patcher. Does not call OpenAI."""
from pathlib import Path
import tempfile, zipfile
from PIL import Image
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.pptx_patch import build_pptx

with tempfile.TemporaryDirectory() as td:
    td = Path(td)
    opening = td / "opening.png"
    divider = td / "divider.png"
    closing = td / "closing.png"
    logo = td / "logo.png"
    Image.new("RGB", (2048,1152), "#DDD8CF").save(opening)
    Image.new("RGB", (2048,1152), "#C8C4BC").save(divider)
    Image.new("RGB", (2048,1152), "#B7B2AA").save(closing)
    Image.new("RGBA", (1000,220), (0,0,0,0)).save(logo)
    out = td / "test.pptx"
    palette = ["#2B2D2F", "#A5A6A8", "#006F61", "#B45A8A", "#297FB8", "#D39D36"]
    build_pptx(ROOT / "app/templates/base_template.pptx", out, palette, logo, opening, divider, closing)
    with zipfile.ZipFile(out) as z:
        assert "ppt/media/generated_closing.png" in z.namelist()
        assert b"generated_closing.png" in z.read("ppt/slideLayouts/_rels/slideLayout14.xml.rels")
        theme = z.read("ppt/theme/theme1.xml")
        for c in palette:
            assert c[1:].encode() in theme
    print("OK — PPTX patcher preserved the template and applied replacements.")
