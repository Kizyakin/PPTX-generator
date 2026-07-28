from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import threading
import time
import uuid
import zipfile
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .ai import (
    analyze_brand_web,
    build_closing_prompt,
    build_divider_prompt,
    build_opening_prompt,
    build_production_opening_prompt,
    build_production_content_prompt,
    build_production_divider_prompt,
    build_production_closing_prompt,
    closing_uses_products,
    image_edit_with_retry,
    test_provider,
)
from .config import DATA_DIR, STATIC_DIR, TEMPLATE_PATH
from .logo_cleaner import clean_logo_background
from .model_catalog import provider_models
from .palette import Candidate, choose_palette, image_candidates, website_candidates
from .pptx_patch import build_pptx
from .production_pptx import build_production_brief_pptx
from .provider_settings import (
    PRESETS,
    ProviderSettings,
    load_settings,
    save_settings,
    suggest_provider_from_key,
    temporary_custom_preset,
)

APP_VERSION = "0.5.1-render"
app = FastAPI(title="Milestone Template Generator", version=APP_VERSION)
DATA_DIR.mkdir(parents=True, exist_ok=True)

APP_USERNAME = os.getenv("APP_USERNAME", "milestone")
APP_PASSWORD = os.getenv("APP_PASSWORD", "")


@app.middleware("http")
async def basic_auth(request: Request, call_next):
    # Leave auth disabled for local development unless APP_PASSWORD is set.
    # On a public deployment (including Render), set APP_PASSWORD to protect provider keys and generation endpoints.
    if not APP_PASSWORD or request.url.path == "/api/health":
        return await call_next(request)
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Basic "):
        try:
            import base64
            raw = base64.b64decode(auth[6:]).decode("utf-8")
            username, password = raw.split(":", 1)
            if secrets.compare_digest(username, APP_USERNAME) and secrets.compare_digest(password, APP_PASSWORD):
                return await call_next(request)
        except Exception:
            pass
    return Response(
        status_code=401,
        headers={"WWW-Authenticate": 'Basic realm="Milestone Template Generator"'},
        content="Authentication required",
    )


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

ALLOWED_VARIANTS = {"light", "dark", "glassmorphism"}
ALLOWED_MODES = {"brand_template", "production_brief"}
MILESTONE_DARK = Path(__file__).resolve().parent / "assets" / "milestone_logo_dark.png"
GENERATION_LOCK = threading.Lock()
MAX_LOGO_BYTES = 12 * 1024 * 1024
MAX_PRODUCT_BYTES = 30 * 1024 * 1024
JOB_MAX_AGE_SECONDS = 8 * 60 * 60


def safe_name(name: str) -> str:
    name = re.sub(r"[^\w\-. А-Яа-яЁё]", "_", name, flags=re.UNICODE).strip(" ._")
    return name or "Brand"


async def save_upload(upload: UploadFile, path: Path, max_bytes: int) -> Path:
    written = 0
    try:
        with path.open("wb") as f:
            while chunk := await upload.read(1024 * 1024):
                written += len(chunk)
                if written > max_bytes:
                    raise HTTPException(413, f"Файл слишком большой. Лимит: {max_bytes // (1024 * 1024)} МБ")
                f.write(chunk)
        return path
    except Exception:
        path.unlink(missing_ok=True)
        raise


def cleanup_old_jobs() -> None:
    """Bound ephemeral-disk usage during a long-lived Render instance."""
    cutoff = time.time() - JOB_MAX_AGE_SECONDS
    if not DATA_DIR.exists():
        return
    for child in DATA_DIR.iterdir():
        if not child.is_dir():
            continue
        try:
            if child.stat().st_mtime < cutoff:
                shutil.rmtree(child, ignore_errors=True)
        except OSError:
            pass


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
def health():
    required = [TEMPLATE_PATH, STATIC_DIR / "index.html", MILESTONE_DARK]
    missing = [str(p.name) for p in required if not p.exists()]
    if missing:
        raise HTTPException(503, "Deploy incomplete; missing: " + ", ".join(missing))
    return {"ok": True, "version": APP_VERSION, "generation_busy": GENERATION_LOCK.locked()}


class ProviderSettingsRequest(BaseModel):
    provider: str = "openai"
    api_key: str = ""
    text_model: str = ""
    image_model: str = ""
    base_url: str = ""
    image_endpoint: str = ""
    image_quality: str = "medium"


class DetectKeyRequest(BaseModel):
    api_key: str


@app.get("/api/settings")
def get_settings():
    return {"settings": load_settings().public_dict(), "presets": PRESETS}



@app.get("/api/models")
def get_models(provider: str = ""):
    settings = load_settings()
    requested = provider.strip().lower()
    if requested and requested in PRESETS and requested != settings.provider:
        preset = PRESETS[requested]
        settings = ProviderSettings(
            provider=requested,
            api_key="",
            text_model=preset.get("text_model", ""),
            image_model=preset.get("image_model", ""),
            base_url=preset.get("base_url", ""),
            image_endpoint=preset.get("image_endpoint", ""),
            image_quality=settings.image_quality,
        )
    models = provider_models(settings)
    return {"provider": settings.provider, "selected": settings.image_model, "models": models}

@app.post("/api/settings/detect")
def detect_key(req: DetectKeyRequest):
    key = req.api_key.strip()
    if not key:
        return {"match": None, "temporary": None}
    match = suggest_provider_from_key(key)
    if match:
        return {"match": match, "temporary": None}
    return {"match": None, "temporary": temporary_custom_preset(key)}


@app.post("/api/settings")
def update_settings(req: ProviderSettingsRequest):
    if GENERATION_LOCK.locked():
        raise HTTPException(409, "Дождись завершения текущей генерации перед сменой API")
    current = load_settings()
    provider = req.provider.strip() or "custom"
    # Never carry a saved key across providers. Reusing an OpenAI key after
    # switching to Qwen/WaveSpeed/etc. produces confusing 401/402 failures and
    # can expose credentials to the wrong endpoint. A blank key is only allowed
    # to mean 'keep the saved key' when the provider itself did not change.
    key = req.api_key.strip() or (current.api_key if provider == current.provider else "")
    settings = ProviderSettings(
        provider=provider,
        api_key=key,
        text_model=req.text_model.strip(),
        image_model=req.image_model.strip(),
        base_url=req.base_url.strip().rstrip("/"),
        image_endpoint=req.image_endpoint.strip(),
        image_quality=req.image_quality.strip() or "medium",
    )
    if not key:
        raise HTTPException(400, "Введи API key")
    if not settings.image_model:
        raise HTTPException(400, "Укажи image model")
    if not settings.base_url and settings.provider != "qwen":
        raise HTTPException(400, "Укажи Base URL")
    # Text model may be blank for a custom image-only provider. In this case brand analysis
    # gracefully falls back to scraped site data and palette extraction.
    save_settings(settings)
    return {"ok": True, "settings": settings.public_dict()}


@app.post("/api/settings/test")
def test_settings(req: ProviderSettingsRequest):
    current = load_settings()
    provider = req.provider.strip() or "custom"
    key = req.api_key.strip() or (current.api_key if provider == current.provider else "")
    settings = ProviderSettings(
        provider=provider,
        api_key=key,
        text_model=req.text_model.strip(),
        image_model=req.image_model.strip(),
        base_url=req.base_url.strip().rstrip("/"),
        image_endpoint=req.image_endpoint.strip(),
        image_quality=req.image_quality.strip() or "medium",
    )
    if not settings.text_model:
        return {"ok": True, "message": "Image-only preset: text model не задан, проверка text API пропущена."}
    try:
        return test_provider(settings)
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/analyze")
async def analyze(
    brand_name: Annotated[str, Form()],
    website: Annotated[str, Form()],
    mode: Annotated[str, Form()] = "brand_template",
    comment: Annotated[str, Form()] = "",
    logo: Annotated[UploadFile, File()] = None,
    products: Annotated[list[UploadFile], File()] = [],
):
    mode = mode.strip().lower()
    if mode not in ALLOWED_MODES:
        raise HTTPException(400, "Неизвестный режим генерации")
    if not logo:
        raise HTTPException(400, "Нужен логотип")
    if mode == "brand_template" and not 2 <= len(products) <= 4:
        raise HTTPException(400, "Для Brand Template загрузи от 2 до 4 продуктов")

    cleanup_old_jobs()
    job_id = uuid.uuid4().hex[:12]
    job = DATA_DIR / job_id
    (job / "products").mkdir(parents=True)

    # Frontend normalizes SVG/JPG/PNG to PNG. Server then removes a connected flat background
    # while preserving internal light details and real transparency.
    raw_logo = await save_upload(logo, job / "logo_raw.png", MAX_LOGO_BYTES)
    logo_path = clean_logo_background(raw_logo, job / "logo_clean.png")

    product_paths: list[Path] = []
    for i, up in enumerate(products, 1):
        ext = Path(up.filename or "product.png").suffix.lower()
        if ext not in {".png", ".jpg", ".jpeg", ".webp"}:
            ext = ".png"
        product_paths.append(await save_upload(up, job / "products" / f"product_{i}{ext}", MAX_PRODUCT_BYTES))

    web_colors, site_summary = website_candidates(website)
    candidates: list[Candidate] = list(web_colors)
    candidates += image_candidates(logo_path, "logo", 2.5, 12)
    for p in product_paths:
        candidates += image_candidates(p, "product", 1.25, 8)
    palette = choose_palette(candidates)

    try:
        settings = load_settings()
        if not settings.text_model:
            raise RuntimeError("text model not configured")
        brand_notes = analyze_brand_web(brand_name, website, site_summary)
    except Exception:
        brand_notes = f"Автоанализ LLM недоступен; генерация использует сайт, палитру, логотип и продукты. Метаданные сайта: {site_summary}".strip()

    state = {
        "mode": mode,
        "brand_name": brand_name,
        "website": website,
        "comment": comment,
        "logo": str(logo_path),
        "products": [str(p) for p in product_paths],
        "palette": palette,
        "brand_notes": brand_notes,
    }
    (job / "state.json").write_text(json.dumps(state, ensure_ascii=False, indent=2), "utf-8")
    return {"job_id": job_id, "palette": palette, "brand_notes": brand_notes}


class GenerateRequest(BaseModel):
    job_id: str
    palette: list[str] = Field(min_length=6, max_length=6)
    comment: str = ""
    variants: list[str] = Field(default_factory=lambda: ["light"])


def _generate_variant(job: Path, state: dict, palette: list[str], comment: str, variant: str) -> Path:
    opening = job / f"opening_{variant}.png"
    divider = job / f"divider_{variant}.png"
    closing = job / f"closing_{variant}.png"
    products = [Path(p) for p in state["products"]]

    image_edit_with_retry(
        products,
        build_opening_prompt(state["brand_name"], state["website"], palette, state["brand_notes"], comment, variant),
        opening,
    )
    image_edit_with_retry(
        [opening],
        build_divider_prompt(state["brand_name"], palette, state["brand_notes"], comment, variant),
        divider,
    )

    include_products = closing_uses_products(comment)
    closing_inputs = [opening] + (products if include_products else [])
    image_edit_with_retry(
        closing_inputs,
        build_closing_prompt(state["brand_name"], palette, state["brand_notes"], comment, include_products, variant),
        closing,
    )

    output = job / f"{safe_name(state['brand_name'])}_template_{variant}.pptx"
    build_pptx(TEMPLATE_PATH, output, palette, Path(state["logo"]), opening, divider, closing)
    return output


def _generate_production_brief(job: Path, state: dict, palette: list[str]) -> Path:
    opening = job / "production_opening.png"
    content_a = job / "production_content_a.png"
    content_b = job / "production_content_b.png"
    divider = job / "production_divider.png"
    closing = job / "production_closing.png"
    logo = Path(state["logo"])

    image_edit_with_retry(
        [logo],
        build_production_opening_prompt(state["brand_name"], state["website"], palette, state["brand_notes"]),
        opening,
    )
    image_edit_with_retry([opening], build_production_content_prompt(state["brand_name"], palette, state["brand_notes"], 1), content_a)
    image_edit_with_retry([opening], build_production_content_prompt(state["brand_name"], palette, state["brand_notes"], 2), content_b)
    image_edit_with_retry([opening], build_production_divider_prompt(state["brand_name"], palette, state["brand_notes"]), divider)
    image_edit_with_retry([opening], build_production_closing_prompt(state["brand_name"], palette, state["brand_notes"]), closing)

    output = job / f"{safe_name(state['brand_name'])}_production_brief.pptx"
    build_production_brief_pptx(
        output=output,
        palette=palette,
        brand_logo=logo,
        milestone_dark=MILESTONE_DARK,
        opening=opening,
        content_a=content_a,
        content_b=content_b,
        divider=divider,
        closing=closing,
    )
    return output


@app.post("/api/generate")
def generate(req: GenerateRequest):
    if not GENERATION_LOCK.acquire(blocking=False):
        raise HTTPException(409, "Уже идёт другая генерация. Дождись её завершения.")
    try:
        job = DATA_DIR / req.job_id
        state_path = job / "state.json"
        if not state_path.exists():
            raise HTTPException(404, "Сессия не найдена. На Free Render она могла исчезнуть после перезапуска — запусти анализ бренда ещё раз.")
        state = json.loads(state_path.read_text("utf-8"))
        palette = [c.strip().upper() if c.strip().startswith("#") else "#" + c.strip().upper() for c in req.palette]
        if any(not re.fullmatch(r"#[0-9A-F]{6}", c) for c in palette):
            raise HTTPException(400, "Палитра должна содержать 6 корректных HEX-цветов вида #RRGGBB")
        comment = req.comment or state.get("comment", "")
        if state.get("mode") == "production_brief":
            try:
                output = _generate_production_brief(job, state, palette)
                return {"download_url": f"/api/download/{req.job_id}/{output.name}", "kind": "pptx", "variants": ["production_brief"]}
            except HTTPException:
                raise
            except Exception as exc:
                raise HTTPException(500, f"Генерация Production Brief не завершена: {exc}") from exc

        variants = []
        for v in req.variants:
            v = v.strip().lower()
            if v in ALLOWED_VARIANTS and v not in variants:
                variants.append(v)
        if not variants:
            raise HTTPException(400, "Выбери хотя бы одну версию: Light, Dark или Glassmorphism")

        try:
            outputs = [_generate_variant(job, state, palette, comment, variant) for variant in variants]
            if len(outputs) == 1:
                output = outputs[0]
                return {"download_url": f"/api/download/{req.job_id}/{output.name}", "kind": "pptx", "variants": variants}
            zpath = job / f"{safe_name(state['brand_name'])}_templates_{'_'.join(variants)}.zip"
            with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
                for p in outputs:
                    z.write(p, p.name)
            return {"download_url": f"/api/download/{req.job_id}/{zpath.name}", "kind": "zip", "variants": variants}
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(500, f"Генерация не завершена: {exc}") from exc
    finally:
        GENERATION_LOCK.release()


@app.get("/api/download/{job_id}/{filename}")
def download(job_id: str, filename: str):
    job = (DATA_DIR / job_id).resolve()
    path = (job / filename).resolve()
    if job not in path.parents or not path.exists():
        raise HTTPException(404, "Файл не найден")
    return FileResponse(path, filename=path.name, media_type="application/octet-stream")
