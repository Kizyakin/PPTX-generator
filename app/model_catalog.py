from __future__ import annotations

from typing import Any
import httpx

from .provider_settings import ProviderSettings

# Fallbacks are only shown when a live catalogue cannot be queried.
# WaveSpeed prices below are base prices; the provider can charge more for larger/advanced settings.
STATIC_MODELS: dict[str, list[dict[str, Any]]] = {
    "openai": [
        {"id": "gpt-image-2", "label": "GPT Image 2", "price": None, "price_note": "по тарифу OpenAI", "capability": "multi-reference edit"},
    ],
    "openrouter": [
        {"id": "openai/gpt-image-2", "label": "GPT Image 2 via OpenRouter", "price": None, "price_note": "по тарифу OpenRouter", "capability": "reference images"},
    ],
    "gemini": [
        {"id": "gemini-3.1-flash-image", "label": "Gemini 3.1 Flash Image", "price": None, "price_note": "по тарифу Google", "capability": "multi-reference"},
    ],
    "qwen": [
        {"id": "qwen-image-2.0-pro", "label": "Qwen Image 2.0 Pro", "price": None, "price_note": "по тарифу Alibaba", "capability": "reference image"},
    ],
    "xai": [
        {"id": "grok-imagine-image-quality", "label": "Grok Imagine Image Quality", "price": None, "price_note": "по тарифу xAI", "capability": "image edit"},
    ],
    "wavespeed": [
        {"id": "bytedance/seedream-v5.0-pro/edit", "label": "Seedream V5.0 Pro Edit", "price": 0.045, "price_note": "от $0.045/run", "capability": "up to 10 refs"},
        {"id": "google/nano-banana-2/edit-fast", "label": "Nano Banana 2 Edit Fast", "price": 0.045, "price_note": "от $0.045/image", "capability": "fast edit"},
        {"id": "google/nano-banana-2/edit", "label": "Nano Banana 2 Edit", "price": 0.070, "price_note": "от $0.070/run", "capability": "edit"},
        {"id": "google/nano-banana-pro/edit-multi", "label": "Nano Banana Pro Edit Multi", "price": 0.070, "price_note": "$0.070/image", "capability": "multi-reference"},
        {"id": "wavespeed-ai/flux-kontext-pro", "label": "Flux Kontext Pro", "price": 0.040, "price_note": "от $0.040/run", "capability": "single-reference edit"},
        {"id": "wavespeed-ai/flux-kontext-max", "label": "Flux Kontext Max", "price": 0.080, "price_note": "от $0.080/run", "capability": "single-reference edit"},
    ],
    "renderful": [
        {"id": "seedream-4.5-edit-sequential", "label": "Seedream 4.5 Edit Sequential", "price": 0.040, "price_note": "$0.040/run", "capability": "multi-reference · up to 10 refs"},
        {"id": "nano-banana-2-i2i", "label": "Nano Banana 2 · Image to Image", "price": None, "price_note": "live price from Renderful", "capability": "multi-reference · up to 14 refs"},
        {"id": "seedream-5.0-lite-i2i", "label": "Seedream 5.0 Lite · Image to Image", "price": None, "price_note": "live price from Renderful", "capability": "multi-reference · up to 14 refs"},
    ],
}


def _friendly_name(model_id: str) -> str:
    return model_id.replace("/", " · ").replace("-", " ").title()


def wavespeed_models(api_key: str) -> list[dict[str, Any]]:
    if not api_key:
        return STATIC_MODELS["wavespeed"]
    try:
        with httpx.Client(timeout=30.0) as http:
            r = http.get(
                "https://api.wavespeed.ai/api/v3/models",
                headers={"Authorization": f"Bearer {api_key}"},
            )
            r.raise_for_status()
            body = r.json()
        if body.get("code") != 200:
            return STATIC_MODELS["wavespeed"]
        models = []
        for m in body.get("data", []):
            if m.get("type") != "image-to-image":
                continue
            model_id = m.get("model_id") or m.get("name")
            if not model_id:
                continue
            price = m.get("base_price")
            schema = {}
            for api in (m.get("api_schema") or {}).get("api_schemas", []):
                if api.get("method") == "POST":
                    schema = api
                    break
            props = ((schema.get("request_schema") or {}).get("properties") or {})
            multi = any(k in props for k in ("images", "image_urls", "reference_images", "image_list"))
            models.append({
                "id": model_id,
                "label": m.get("name") or _friendly_name(model_id),
                "price": float(price) if isinstance(price, (int, float)) else None,
                "price_note": f"от ${float(price):.4f}/run" if isinstance(price, (int, float)) else "цена по API",
                "capability": "multi-reference" if multi else "image edit",
                "api_path": schema.get("api_path", ""),
                "request_properties": list(props.keys()),
            })
        # Show practical affordable models first, then alphabetically.
        models.sort(key=lambda x: (x["price"] is None, x["price"] if x["price"] is not None else 999, x["label"]))
        return models or STATIC_MODELS["wavespeed"]
    except Exception:
        return STATIC_MODELS["wavespeed"]



def _as_float_price(value: Any) -> float | None:
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        import re
        m = re.search(r"(?:\$)?(\d+(?:\.\d+)?)", value)
        return float(m.group(1)) if m else None
    if isinstance(value, dict):
        for key in ("base", "price", "amount", "min", "minimum"):
            if key in value:
                parsed = _as_float_price(value[key])
                if parsed is not None:
                    return parsed
    return None


def renderful_models(api_key: str) -> list[dict[str, Any]]:
    """Load Renderful image-to-image catalogue and normalize it for the UI.

    Renderful updates its model catalogue frequently, so this parser intentionally accepts
    several response field names and falls back to a small known-good list when unavailable.
    """
    if not api_key:
        return STATIC_MODELS["renderful"]
    try:
        with httpx.Client(timeout=30.0) as http:
            r = http.get(
                "https://api.renderful.ai/api/v1/models",
                params={"type": "image-to-image"},
                headers={"Authorization": f"Bearer {api_key}"},
            )
            r.raise_for_status()
            body = r.json()
        raw = body.get("data") if isinstance(body, dict) else body
        if isinstance(raw, dict):
            raw = raw.get("models") or raw.get("items") or raw.get("data") or []
        if not isinstance(raw, list):
            raw = body.get("models", []) if isinstance(body, dict) else []
        models = []
        for m in raw:
            if not isinstance(m, dict):
                continue
            mode = str(m.get("type") or m.get("mode") or m.get("generation_type") or "").lower()
            if mode and mode not in {"image-to-image", "image_to_image", "i2i"}:
                continue
            model_id = m.get("id") or m.get("model") or m.get("slug") or m.get("model_id")
            if not model_id:
                continue
            label = m.get("name") or m.get("display_name") or m.get("label") or _friendly_name(str(model_id))
            price = _as_float_price(m.get("price") or m.get("base_price") or m.get("pricing") or m.get("cost"))
            max_refs = m.get("max_images") or m.get("max_inputs") or m.get("max_reference_images")
            capability = "image edit"
            if isinstance(max_refs, int) and max_refs > 1:
                capability = f"multi-reference · up to {max_refs} refs"
            elif any(k in m for k in ("images", "image_urls", "reference_images")):
                capability = "multi-reference"
            models.append({
                "id": str(model_id),
                "label": str(label),
                "price": price,
                "price_note": f"от ${price:.4f}/run" if price is not None else "цена по API Renderful",
                "capability": capability,
            })
        models.sort(key=lambda x: (x["price"] is None, x["price"] if x["price"] is not None else 999, x["label"]))
        return models or STATIC_MODELS["renderful"]
    except Exception:
        return STATIC_MODELS["renderful"]

def provider_models(settings: ProviderSettings) -> list[dict[str, Any]]:
    if settings.provider == "wavespeed":
        return wavespeed_models(settings.api_key)
    if settings.provider == "renderful":
        return renderful_models(settings.api_key)
    return STATIC_MODELS.get(settings.provider, [])
