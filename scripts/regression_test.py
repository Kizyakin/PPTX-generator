"""Offline regression smoke test for both generation modes.

Run after installing requirements:
    python scripts/regression_test.py

No paid image API calls are made: image generation and website analysis are stubbed,
while the real PPTX builders, API routes, validation, logo cleaner, ZIP packaging,
and both mode branches are exercised.
"""
from __future__ import annotations

import json
from PIL import Image

import io
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# The offline test never performs a real OpenAI call. This fallback only makes the
# smoke test runnable in constrained CI sandboxes where optional network installs
# are unavailable; Render still installs the real dependency from requirements.txt.
try:
    import openai  # noqa: F401
except ModuleNotFoundError:
    import types
    stub = types.ModuleType("openai")
    class _OfflineOpenAI:
        def __init__(self, *args, **kwargs):
            pass
    stub.OpenAI = _OfflineOpenAI
    sys.modules["openai"] = stub

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from pptx import Presentation

import app.main as main
import app.provider_settings as provider_settings


def _png_bytes(color=(30, 60, 90), size=(500, 300)) -> bytes:
    bio = io.BytesIO()
    im = Image.new("RGB", size, color)
    ImageDraw.Draw(im).rectangle((100, 70, 400, 230), fill=(220, 120, 40))
    im.save(bio, "PNG")
    return bio.getvalue()


_EDIT_COUNTER = 0

def _fake_edit(inputs: list[Path], prompt: str, output: Path) -> Path:
    global _EDIT_COUNTER
    _EDIT_COUNTER += 1
    marker = _EDIT_COUNTER % 255
    Image.new("RGB", (1920, 1080), (80, 90, marker)).save(output, "PNG")
    return output


def main_test() -> None:
    root = Path(tempfile.mkdtemp(prefix="milestone-regression-"))
    main.DATA_DIR = root / "data"
    main.DATA_DIR.mkdir()
    provider_settings.SETTINGS_PATH = root / "provider_settings.json"

    main.image_edit_with_retry = _fake_edit
    main.website_candidates = lambda url: (
        [
            main.Candidate("#1A1A1A", 5, "website"),
            main.Candidate("#777777", 4, "website"),
            main.Candidate("#FF5500", 6, "website"),
            main.Candidate("#00AACC", 5, "website"),
            main.Candidate("#663399", 4, "website"),
            main.Candidate("#F0B000", 4, "website"),
        ],
        "Regression test brand site",
    )
    main.analyze_brand_web = lambda *args, **kwargs: "Regression brand notes"

    client = TestClient(main.app)
    health = client.get("/api/health")
    assert health.status_code == 200 and health.json()["ok"] is True

    # Provider key isolation: a saved key can only be reused for the same provider.
    r = client.post(
        "/api/settings",
        json={
            "provider": "openai",
            "api_key": "sk-proj-regression-test-key",
            "text_model": "gpt-test",
            "image_model": "gpt-image-2",
            "base_url": "https://api.openai.com/v1",
            "image_endpoint": "",
            "image_quality": "medium",
        },
    )
    assert r.status_code == 200, r.text
    r = client.post(
        "/api/settings",
        json={
            "provider": "qwen",
            "api_key": "",
            "text_model": "qwen-plus",
            "image_model": "qwen-image-2.0-pro",
            "base_url": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
            "image_endpoint": "https://example.invalid/image",
            "image_quality": "medium",
        },
    )
    assert r.status_code == 400 and "API key" in r.text, r.text

    # Render free instance protection: settings cannot change while a generation is active.
    assert main.GENERATION_LOCK.acquire(blocking=False)
    try:
        locked = client.post(
            "/api/settings",
            json={
                "provider": "openai",
                "api_key": "sk-proj-other",
                "text_model": "gpt-test",
                "image_model": "gpt-image-2",
                "base_url": "https://api.openai.com/v1",
                "image_endpoint": "",
                "image_quality": "medium",
            },
        )
        assert locked.status_code == 409, locked.text
    finally:
        main.GENERATION_LOCK.release()

    logo = ("logo.png", _png_bytes((250, 250, 250), (600, 250)), "image/png")
    product_1 = ("p1.png", _png_bytes((200, 30, 30)), "image/png")
    product_2 = ("p2.png", _png_bytes((30, 120, 60)), "image/png")

    # Existing Brand Template path + all style variants.
    r = client.post(
        "/api/analyze",
        data={"brand_name": "Regression Brand", "website": "https://example.com", "mode": "brand_template", "comment": "test"},
        files=[("logo", logo), ("products", product_1), ("products", product_2)],
    )
    assert r.status_code == 200, r.text
    brand = r.json()
    assert len(brand["palette"]) == 6
    r = client.post(
        "/api/generate",
        json={"job_id": brand["job_id"], "palette": brand["palette"], "comment": "", "variants": ["light", "dark", "glassmorphism"]},
    )
    assert r.status_code == 200, r.text
    result = r.json()
    assert result["kind"] == "zip" and len(result["variants"]) == 3
    assert len(result.get("slides", [])) == 9
    assert client.get(result["slides"][0]["image_url"].split('?')[0]).status_code == 200
    regen = client.post(
        "/api/regenerate-slide",
        json={"job_id": brand["job_id"], "palette": brand["palette"], "comment": "", "slide_id": "divider", "variant": "light"},
    )
    assert regen.status_code == 200, regen.text
    regenerated_brand = regen.json()
    assert any(s["id"] == "divider" and s["variant"] == "light" for s in regenerated_brand.get("slides", []))
    assert client.get(regenerated_brand["download_url"]).status_code == 200

    # Opening regeneration must refresh Opening + Divider + Closing for the same Brand variant,
    # while leaving the other variants untouched. Preview URLs must change even within one second.
    before_brand_urls = {(s["id"], s["variant"]): s["image_url"] for s in regenerated_brand["slides"]}
    opening_regen = client.post(
        "/api/regenerate-slide",
        json={"job_id": brand["job_id"], "palette": brand["palette"], "comment": "", "slide_id": "opening", "variant": "light"},
    )
    assert opening_regen.status_code == 200, opening_regen.text
    after_brand = opening_regen.json()
    after_brand_urls = {(s["id"], s["variant"]): s["image_url"] for s in after_brand["slides"]}
    for sid in ("opening", "divider", "closing"):
        assert after_brand_urls[(sid, "light")] != before_brand_urls[(sid, "light")], sid
    for variant_name in ("dark", "glassmorphism"):
        for sid in ("opening", "divider", "closing"):
            assert after_brand_urls[(sid, variant_name)] == before_brand_urls[(sid, variant_name)]
    invalid_regen = client.post(
        "/api/regenerate-slide",
        json={"job_id": brand["job_id"], "palette": brand["palette"], "comment": "", "slide_id": "content_a", "variant": "light"},
    )
    assert invalid_regen.status_code == 400, invalid_regen.text
    zip_path = main.DATA_DIR / brand["job_id"] / Path(regenerated_brand["download_url"]).name
    with zipfile.ZipFile(zip_path) as archive:
        names = archive.namelist()
        assert len(names) == 3
        for name in names:
            pptx_path = root / name
            pptx_path.write_bytes(archive.read(name))
            assert len(Presentation(pptx_path).slides) >= 1

    # New Production Brief path: logo only, no style variants, master-reference + five layouts.
    logo_2 = ("logo.png", _png_bytes((245, 245, 245), (600, 250)), "image/png")
    r = client.post(
        "/api/analyze",
        data={"brand_name": "Production Brand", "website": "https://example.com", "mode": "production_brief", "comment": ""},
        files=[("logo", logo_2)],
    )
    assert r.status_code == 200, r.text
    production = r.json()
    r = client.post(
        "/api/generate",
        json={"job_id": production["job_id"], "palette": production["palette"], "comment": "", "variants": []},
    )
    assert r.status_code == 200, r.text
    prod_result = r.json()
    assert len(prod_result.get("slides", [])) == 5
    regen = client.post(
        "/api/regenerate-slide",
        json={"job_id": production["job_id"], "palette": production["palette"], "comment": "", "slide_id": "content_a", "variant": ""},
    )
    assert regen.status_code == 200, regen.text
    regenerated_prod = regen.json()
    assert client.get(regenerated_prod["download_url"]).status_code == 200

    # Production Opening is the style master: regenerating it must refresh every dependent slide.
    before_prod_urls = {s["id"]: s["image_url"] for s in regenerated_prod["slides"]}
    opening_regen = client.post(
        "/api/regenerate-slide",
        json={"job_id": production["job_id"], "palette": production["palette"], "comment": "", "slide_id": "opening", "variant": ""},
    )
    assert opening_regen.status_code == 200, opening_regen.text
    after_prod = opening_regen.json()
    after_prod_urls = {s["id"]: s["image_url"] for s in after_prod["slides"]}
    for sid in ("opening", "content_a", "content_b", "divider", "closing"):
        assert after_prod_urls[sid] != before_prod_urls[sid], sid
    invalid_regen = client.post(
        "/api/regenerate-slide",
        json={"job_id": production["job_id"], "palette": production["palette"], "comment": "", "slide_id": "wrong_slide", "variant": ""},
    )
    assert invalid_regen.status_code == 400, invalid_regen.text
    pptx_path = main.DATA_DIR / production["job_id"] / Path(regenerated_prod["download_url"]).name
    prs = Presentation(pptx_path)
    assert len(prs.slides) == 6
    assert round(prs.slide_width / prs.slide_height, 3) == round(13.333333 / 7.5, 3)

    # Renderful payload regression: 10 heavy/noisy references must be optimized below
    # the 760 KB safe JSON target without modifying the source files.
    import hashlib
    import random
    from app.ai import _renderful_payload, _renderful_api_root
    from app.provider_settings import ProviderSettings

    heavy_refs = []
    source_hashes = {}
    rng = random.Random(12345)
    for i in range(10):
        # 1200x900 deterministic noise is deliberately hard to JPEG-compress.
        raw = bytes(rng.randrange(256) for _ in range(1200 * 900 * 3))
        im = Image.frombytes("RGB", (1200, 900), raw)
        ref = root / f"renderful-heavy-{i}.png"
        im.save(ref, "PNG")
        heavy_refs.append(ref)
        source_hashes[ref] = hashlib.sha256(ref.read_bytes()).hexdigest()

    renderful_settings = ProviderSettings(
        provider="renderful", api_key="sc_test_renderful_key_1234567890",
        image_model="seedream-4.5-edit-sequential",
        base_url="https://example.invalid/api/v1/generations",
    )
    rf_payload = _renderful_payload(renderful_settings, heavy_refs, "Regression reference payload")
    rf_size = len(json.dumps(rf_payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    assert rf_size <= 760_000, rf_size
    assert len(rf_payload["images"]) == 10
    assert all(x.startswith("data:image/jpeg;base64,") for x in rf_payload["images"])
    assert _renderful_api_root(renderful_settings) == "https://api.renderful.ai/api/v1"
    for ref in heavy_refs:
        assert hashlib.sha256(ref.read_bytes()).hexdigest() == source_hashes[ref]

    # UI regression guard: Production Brief must hide style variants and palette must not overflow.
    html = (Path(__file__).resolve().parents[1] / "app" / "static" / "index.html").read_text(encoding="utf-8")
    assert ".hidden{display:none!important}" in html
    assert "grid-template-columns:repeat(6,minmax(0,1fr))" in html
    assert "$('#variantsWrap').classList.toggle('hidden',prod)" in html
    assert 'Regenerate slide' in html
    assert 'Preview всех слайдов' in html
    assert 'function openPreview' in html

    # Server-side validation must not rely on the browser.
    r = client.post(
        "/api/analyze",
        data={"brand_name": "Invalid", "website": "https://example.com", "mode": "brand_template"},
        files=[("logo", ("logo.png", _png_bytes(), "image/png"))],
    )
    assert r.status_code == 400
    r = client.post(
        "/api/generate",
        json={"job_id": brand["job_id"], "palette": ["BAD"] * 6, "variants": ["light"]},
    )
    assert r.status_code == 400

    # Asset/download routes must not escape DATA_DIR via crafted job ids or filenames.
    assert client.get("/api/asset/../outside/secret.png").status_code in {404, 405}
    assert client.get("/api/download/../outside/secret.pptx").status_code in {404, 405}

    print("OK — regression smoke test passed for Brand Template + Production Brief.")


if __name__ == "__main__":
    main_test()
