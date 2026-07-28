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

APP_VERSION = "0.6.0-render"
app = FastAPI(title="Milestone Template Generator", version=APP_VERSION)
DATA_DIR.mkdir(parents=True, exist_ok=True)

APP_USERNAME = os.getenv("APP_USERNAME", "milestone")
APP_PASSWORD = os.getenv("APP_PASSWORD", "")


@app.middleware("http")
async def basic_auth(request: Request, call_next):
    # Leave auth disabled for local development unless APP_PASSWORD is set.
    # On a public deployment (including Render), set APP_PASSWORD to protect provider keys and generation endpoints.
    if not APP_PASSWORD or request.url.path == "/api/health" or request.url.path.startswith("/api/renderful-ref/"):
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
    ref_dir = DATA_DIR.parent / "renderful_refs"
    if ref_dir.exists():
        for ref in ref_dir.glob("*.jpg"):
            try:
                if ref.stat().st_mtime < cutoff:
                    ref.unlink(missing_ok=True)
            except OSError:
                pass


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")




@app.get("/api/renderful-ref/{filename}")
def renderful_reference(filename: str):
    # Public but unguessable, short-lived image URL used only so Renderful can
    # fetch local references. Restrict strictly to generated JPEG token names.
    if not re.fullmatch(r"[A-Za-z0-9]{20,80}\.jpg", filename):
        raise HTTPException(404, "Reference not found")
    ref_dir = DATA_DIR.parent / "renderful_refs"
    path = ref_dir / filename
    if not path.exists() or not path.is_file():
        raise HTTPException(404, "Reference not found")
    # Keep URLs useful during a generation but remove stale assets aggressively.
    if time.time() - path.stat().st_mtime > 2 * 60 * 60:
        path.unlink(missing_ok=True)
        raise HTTPException(404, "Reference expired")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "no-store, max-age=0", "Pragma": "no-cache"})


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
    # Media-only providers still need a real connectivity test. In the previous
    # build Renderful/WaveSpeed returned success here without making any API call
    # simply because text_model is blank.
    if not settings.text_model and settings.provider not in {"wavespeed", "renderful"}:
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


class RegenerateSlideRequest(BaseModel):
    job_id: str
    palette: list[str] = Field(min_length=6, max_length=6)
    comment: str = ""
    slide_id: str
    variant: str = ""


def _normalize_palette(values: list[str]) -> list[str]:
    palette = [c.strip().upper() if c.strip().startswith("#") else "#" + c.strip().upper() for c in values]
    if any(not re.fullmatch(r"#[0-9A-F]{6}", c) for c in palette):
        raise HTTPException(400, "Палитра должна содержать 6 корректных HEX-цветов вида #RRGGBB")
    return palette


def _brand_asset_paths(job: Path, variant: str) -> dict[str, Path]:
    return {
        "opening": job / f"opening_{variant}.png",
        "divider": job / f"divider_{variant}.png",
        "closing": job / f"closing_{variant}.png",
        "pptx": job / f"{safe_name('TEMP')}.pptx",  # overwritten below
    }


def _brand_output_path(job: Path, brand_name: str, variant: str) -> Path:
    return job / f"{safe_name(brand_name)}_template_{variant}.pptx"


def _production_asset_paths(job: Path) -> dict[str, Path]:
    return {
        "opening": job / "production_opening.png",
        "content_a": job / "production_content_a.png",
        "content_b": job / "production_content_b.png",
        "divider": job / "production_divider.png",
        "closing": job / "production_closing.png",
    }


def _production_output_path(job: Path, brand_name: str) -> Path:
    return job / f"{safe_name(brand_name)}_production_brief.pptx"


def _rebuild_brand_variant_pptx(job: Path, state: dict, palette: list[str], variant: str) -> Path:
    assets = _brand_asset_paths(job, variant)
    output = _brand_output_path(job, state['brand_name'], variant)
    build_pptx(TEMPLATE_PATH, output, palette, Path(state["logo"]), assets["opening"], assets["divider"], assets["closing"])
    return output


def _rebuild_production_pptx(job: Path, state: dict, palette: list[str]) -> Path:
    assets = _production_asset_paths(job)
    output = _production_output_path(job, state['brand_name'])
    build_production_brief_pptx(
        output=output,
        palette=palette,
        brand_logo=Path(state["logo"]),
        milestone_dark=MILESTONE_DARK,
        opening=assets["opening"],
        content_a=assets["content_a"],
        content_b=assets["content_b"],
        divider=assets["divider"],
        closing=assets["closing"],
    )
    return output


def _result_payload_brand(job: Path, state: dict, variants: list[str]) -> dict:
    outputs = [_brand_output_path(job, state['brand_name'], v) for v in variants]
    if len(outputs) == 1:
        download_url = f"/api/download/{job.name}/{outputs[0].name}"
        kind = "pptx"
    else:
        zpath = job / f"{safe_name(state['brand_name'])}_templates_{'_'.join(variants)}.zip"
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
            for p in outputs:
                z.write(p, p.name)
        download_url = f"/api/download/{job.name}/{zpath.name}"
        kind = "zip"
    slides = []
    labels = {"opening": "Opening", "divider": "Divider", "closing": "Closing"}
    for v in variants:
        assets = _brand_asset_paths(job, v)
        for sid in ("opening", "divider", "closing"):
            path = assets[sid]
            if path.exists():
                slides.append({
                    "id": sid,
                    "variant": v,
                    "label": f"{labels[sid]} · {v.title()}",
                    "image_url": f"/api/asset/{job.name}/{path.name}?t={path.stat().st_mtime_ns}",
                    "hint": "Перегенерация opening обновит также divider и closing той же версии." if sid == "opening" else "",
                })
    return {"download_url": download_url, "kind": kind, "variants": variants, "slides": slides}


def _result_payload_production(job: Path, state: dict) -> dict:
    output = _production_output_path(job, state['brand_name'])
    labels = {
        "opening": "Opening",
        "content_a": "Content A",
        "content_b": "Content B",
        "divider": "Divider",
        "closing": "Closing",
    }
    hints = {
        "opening": "Перегенерация opening обновит также оба content, divider и closing для сохранения единого стиля.",
        "content_a": "",
        "content_b": "",
        "divider": "",
        "closing": "",
    }
    slides = []
    for sid, path in _production_asset_paths(job).items():
        if path.exists():
            slides.append({
                "id": sid,
                "variant": "",
                "label": labels[sid],
                "image_url": f"/api/asset/{job.name}/{path.name}?t={path.stat().st_mtime_ns}",
                "hint": hints[sid],
            })
    return {"download_url": f"/api/download/{job.name}/{output.name}", "kind": "pptx", "variants": ["production_brief"], "slides": slides}


def _save_generation_manifest(job: Path, payload: dict) -> None:
    (job / 'generation_manifest.json').write_text(json.dumps(payload, ensure_ascii=False, indent=2), 'utf-8')


def _load_state(job_id: str) -> tuple[Path, dict]:
    job = DATA_DIR / job_id
    state_path = job / 'state.json'
    if not state_path.exists():
        raise HTTPException(404, "Сессия не найдена. На Free Render она могла исчезнуть после перезапуска — запусти анализ бренда ещё раз.")
    return job, json.loads(state_path.read_text('utf-8'))


def _assert_mode_slide(state: dict, slide_id: str, variant: str) -> tuple[str, str]:
    mode = state.get('mode')
    slide_id = slide_id.strip().lower()
    variant = variant.strip().lower()
    if mode == 'production_brief':
        if slide_id not in {'opening','content_a','content_b','divider','closing'}:
            raise HTTPException(400, 'Для Production Brief можно перегенерировать только opening, content_a, content_b, divider или closing')
        return mode, ''
    if slide_id not in {'opening','divider','closing'}:
        raise HTTPException(400, 'Для Brand Template можно перегенерировать только opening, divider или closing')
    if variant not in ALLOWED_VARIANTS:
        raise HTTPException(400, 'Укажи корректную версию: light, dark или glassmorphism')
    return mode, variant


def _generate_variant(job: Path, state: dict, palette: list[str], comment: str, variant: str) -> Path:
    assets = _brand_asset_paths(job, variant)
    products = [Path(p) for p in state["products"]]

    image_edit_with_retry(
        products,
        build_opening_prompt(state["brand_name"], state["website"], palette, state["brand_notes"], comment, variant),
        assets["opening"],
    )
    image_edit_with_retry(
        [assets["opening"]],
        build_divider_prompt(state["brand_name"], palette, state["brand_notes"], comment, variant),
        assets["divider"],
    )

    include_products = closing_uses_products(comment)
    closing_inputs = [assets["opening"]] + (products if include_products else [])
    image_edit_with_retry(
        closing_inputs,
        build_closing_prompt(state["brand_name"], palette, state["brand_notes"], comment, include_products, variant),
        assets["closing"],
    )

    return _rebuild_brand_variant_pptx(job, state, palette, variant)


def _generate_production_brief(job: Path, state: dict, palette: list[str]) -> Path:
    assets = _production_asset_paths(job)
    logo = Path(state["logo"])

    image_edit_with_retry(
        [logo],
        build_production_opening_prompt(state["brand_name"], state["website"], palette, state["brand_notes"]),
        assets["opening"],
    )
    image_edit_with_retry([assets["opening"]], build_production_content_prompt(state["brand_name"], palette, state["brand_notes"], 1), assets["content_a"])
    image_edit_with_retry([assets["opening"]], build_production_content_prompt(state["brand_name"], palette, state["brand_notes"], 2), assets["content_b"])
    image_edit_with_retry([assets["opening"]], build_production_divider_prompt(state["brand_name"], palette, state["brand_notes"]), assets["divider"])
    image_edit_with_retry([assets["opening"]], build_production_closing_prompt(state["brand_name"], palette, state["brand_notes"]), assets["closing"])

    return _rebuild_production_pptx(job, state, palette)


@app.post("/api/generate")
def generate(req: GenerateRequest):
    if not GENERATION_LOCK.acquire(blocking=False):
        raise HTTPException(409, "Уже идёт другая генерация. Дождись её завершения.")
    try:
        job, state = _load_state(req.job_id)
        palette = _normalize_palette(req.palette)
        comment = req.comment or state.get("comment", "")
        if state.get("mode") == "production_brief":
            try:
                _generate_production_brief(job, state, palette)
                payload = _result_payload_production(job, state)
                _save_generation_manifest(job, payload)
                return payload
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
            for variant in variants:
                _generate_variant(job, state, palette, comment, variant)
            payload = _result_payload_brand(job, state, variants)
            _save_generation_manifest(job, payload)
            return payload
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(500, f"Генерация не завершена: {exc}") from exc
    finally:
        GENERATION_LOCK.release()




@app.post("/api/regenerate-slide")
def regenerate_slide(req: RegenerateSlideRequest):
    if not GENERATION_LOCK.acquire(blocking=False):
        raise HTTPException(409, "Уже идёт другая генерация. Дождись её завершения.")
    try:
        job, state = _load_state(req.job_id)
        palette = _normalize_palette(req.palette)
        comment = req.comment or state.get("comment", "")
        mode, variant = _assert_mode_slide(state, req.slide_id, req.variant)

        try:
            if mode == 'production_brief':
                assets = _production_asset_paths(job)
                opening = assets['opening']
                logo = Path(state['logo'])
                if req.slide_id == 'opening':
                    image_edit_with_retry([logo], build_production_opening_prompt(state['brand_name'], state['website'], palette, state['brand_notes']), opening)
                    image_edit_with_retry([opening], build_production_content_prompt(state['brand_name'], palette, state['brand_notes'], 1), assets['content_a'])
                    image_edit_with_retry([opening], build_production_content_prompt(state['brand_name'], palette, state['brand_notes'], 2), assets['content_b'])
                    image_edit_with_retry([opening], build_production_divider_prompt(state['brand_name'], palette, state['brand_notes']), assets['divider'])
                    image_edit_with_retry([opening], build_production_closing_prompt(state['brand_name'], palette, state['brand_notes']), assets['closing'])
                elif req.slide_id == 'content_a':
                    image_edit_with_retry([opening], build_production_content_prompt(state['brand_name'], palette, state['brand_notes'], 1), assets['content_a'])
                elif req.slide_id == 'content_b':
                    image_edit_with_retry([opening], build_production_content_prompt(state['brand_name'], palette, state['brand_notes'], 2), assets['content_b'])
                elif req.slide_id == 'divider':
                    image_edit_with_retry([opening], build_production_divider_prompt(state['brand_name'], palette, state['brand_notes']), assets['divider'])
                elif req.slide_id == 'closing':
                    image_edit_with_retry([opening], build_production_closing_prompt(state['brand_name'], palette, state['brand_notes']), assets['closing'])
                _rebuild_production_pptx(job, state, palette)
                payload = _result_payload_production(job, state)
                _save_generation_manifest(job, payload)
                return payload

            assets = _brand_asset_paths(job, variant)
            products = [Path(p) for p in state['products']]
            include_products = closing_uses_products(comment)
            if req.slide_id == 'opening':
                image_edit_with_retry(products, build_opening_prompt(state['brand_name'], state['website'], palette, state['brand_notes'], comment, variant), assets['opening'])
                image_edit_with_retry([assets['opening']], build_divider_prompt(state['brand_name'], palette, state['brand_notes'], comment, variant), assets['divider'])
                closing_inputs = [assets['opening']] + (products if include_products else [])
                image_edit_with_retry(closing_inputs, build_closing_prompt(state['brand_name'], palette, state['brand_notes'], comment, include_products, variant), assets['closing'])
            elif req.slide_id == 'divider':
                image_edit_with_retry([assets['opening']], build_divider_prompt(state['brand_name'], palette, state['brand_notes'], comment, variant), assets['divider'])
            elif req.slide_id == 'closing':
                closing_inputs = [assets['opening']] + (products if include_products else [])
                image_edit_with_retry(closing_inputs, build_closing_prompt(state['brand_name'], palette, state['brand_notes'], comment, include_products, variant), assets['closing'])
            _rebuild_brand_variant_pptx(job, state, palette, variant)

            manifest_path = job / 'generation_manifest.json'
            if manifest_path.exists():
                manifest = json.loads(manifest_path.read_text('utf-8'))
                variants = manifest.get('variants') or [variant]
                variants = [v for v in variants if v in ALLOWED_VARIANTS]
                if variant not in variants:
                    variants.append(variant)
            else:
                variants = [variant]
            payload = _result_payload_brand(job, state, variants)
            _save_generation_manifest(job, payload)
            return payload
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(500, f"Перегенерация слайда не завершена: {exc}") from exc
    finally:
        GENERATION_LOCK.release()


def _safe_job_file(job_id: str, filename: str) -> Path:
    root = DATA_DIR.resolve()
    job = (root / job_id).resolve()
    path = (job / filename).resolve()
    if job.parent != root or path.parent != job or not path.is_file():
        raise HTTPException(404, 'Файл не найден')
    return path


@app.get('/api/asset/{job_id}/{filename}')
def asset(job_id: str, filename: str):
    path = _safe_job_file(job_id, filename)
    media = 'image/png' if path.suffix.lower() == '.png' else 'application/octet-stream'
    return FileResponse(path, media_type=media, headers={'Cache-Control': 'no-cache'})


@app.get("/api/download/{job_id}/{filename}")
def download(job_id: str, filename: str):
    path = _safe_job_file(job_id, filename)
    return FileResponse(path, filename=path.name, media_type="application/octet-stream", headers={'Cache-Control': 'no-cache'})
