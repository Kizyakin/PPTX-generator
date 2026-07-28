from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from pathlib import Path

from .config import DATA_ROOT, ROOT

SETTINGS_PATH = DATA_ROOT / "provider_settings.json"


@dataclass
class ProviderSettings:
    provider: str = "openai"  # openai | openrouter | qwen | gemini | xai | wavespeed | renderful | custom
    api_key: str = ""
    text_model: str = "gpt-5.6"
    image_model: str = "gpt-image-2"
    base_url: str = "https://api.openai.com/v1"
    image_endpoint: str = ""
    image_quality: str = "medium"

    def public_dict(self) -> dict:
        data = asdict(self)
        key = data.pop("api_key", "")
        data["has_api_key"] = bool(key)
        data["api_key_hint"] = key_hint(key)
        data["key_fingerprint"] = key_fingerprint(key) if key else ""
        return data


# Presets intentionally keep every field editable in UI. Provider APIs change; a preset is
# a sensible starting point, not a hard-coded lock-in.
PRESETS = {
    "openai": {
        "label": "OpenAI · GPT Image",
        "text_model": "gpt-5.6",
        "image_model": "gpt-image-2",
        "base_url": "https://api.openai.com/v1",
        "image_endpoint": "",
        "adapter": "openai",
    },
    "openrouter": {
        "label": "OpenRouter · Image API",
        "text_model": "openai/gpt-5.6",
        "image_model": "openai/gpt-image-2",
        "base_url": "https://openrouter.ai/api/v1",
        "image_endpoint": "https://openrouter.ai/api/v1/images",
        "adapter": "openrouter",
    },
    "qwen": {
        "label": "Qwen · Alibaba Model Studio",
        "text_model": "qwen-plus",
        "image_model": "qwen-image-2.0-pro",
        # Legacy Singapore endpoints remain useful because they don't require WorkspaceId.
        "base_url": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
        "image_endpoint": "https://dashscope-intl.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation",
        "adapter": "qwen",
    },
    "gemini": {
        "label": "Google Gemini · Nano Banana",
        "text_model": "gemini-3.1-flash-lite-preview",
        "image_model": "gemini-3.1-flash-image",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "image_endpoint": "https://generativelanguage.googleapis.com/v1beta/interactions",
        "adapter": "gemini",
    },
    "xai": {
        "label": "xAI · Grok Imagine",
        "text_model": "grok-4.5",
        "image_model": "grok-imagine-image-quality",
        "base_url": "https://api.x.ai/v1",
        "image_endpoint": "https://api.x.ai/v1/images/edits",
        "adapter": "openai_compatible",
    },
    "wavespeed": {
        "label": "WaveSpeed · 1000+ models",
        "text_model": "",
        "image_model": "bytedance/seedream-v5.0-pro/edit",
        "base_url": "https://api.wavespeed.ai/api/v3",
        "image_endpoint": "",
        "adapter": "wavespeed",
    },
    "renderful": {
        "label": "Renderful · 500+ models",
        "text_model": "",
        "image_model": "seedream-4.5-edit-sequential",
        "base_url": "https://api.renderful.ai/api/v1",
        "image_endpoint": "https://api.renderful.ai/api/v1/generations",
        "adapter": "renderful",
    },
    "custom": {
        "label": "Custom · OpenAI-compatible",
        "text_model": "",
        "image_model": "",
        "base_url": "",
        "image_endpoint": "",
        "adapter": "openai_compatible",
    },
}


def key_fingerprint(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:10] if key else ""


def key_hint(key: str) -> str:
    if not key:
        return ""
    if len(key) > 12:
        return f"{key[:5]}…{key[-4:]}"
    return "••••••••"


def suggest_provider_from_key(key: str) -> str | None:
    """Conservative, non-network key recognition. Unknown/ambiguous keys stay custom.

    We deliberately do NOT classify generic `sk-...` as OpenAI: Qwen and other providers
    can use the same prefix. The user can still choose a preset manually.
    """
    k = key.strip()
    if not k:
        return None
    if k.startswith("wsk_"):
        return "wavespeed"
    # Renderful docs currently show rf_ keys, but some accounts expose secret
    # credentials beginning with sc. Accept both without forcing generic sc keys
    # from other providers when the user explicitly selected another preset.
    if k.startswith("rf_") or k.startswith("sc_") or k.startswith("sc-") or (k.startswith("sc") and len(k) >= 20):
        return "renderful"
    if k.startswith("sk-or-"):
        return "openrouter"
    if k.startswith("AIza"):
        return "gemini"
    if k.startswith("xai-") or k.startswith("xai_"):
        return "xai"
    if k.startswith("sk-proj-") or k.startswith("sk-svcacct-"):
        return "openai"
    # Generic sk-* is intentionally ambiguous (OpenAI/Qwen/others).
    return None


def temporary_custom_preset(key: str) -> dict:
    fp = key_fingerprint(key)
    return {
        "id": f"custom-{fp}",
        "label": f"Custom · {key_hint(key)}",
        "text_model": "",
        "image_model": "",
        "base_url": "",
        "image_endpoint": "",
        "adapter": "openai_compatible",
        "temporary": True,
        "fingerprint": fp,
    }


def _legacy_env_settings() -> ProviderSettings | None:
    """Migrate settings from MVP 0.1/.env without breaking existing installs."""
    env_path = ROOT / ".env"
    if not env_path.exists():
        return None
    values: dict[str, str] = {}
    for line in env_path.read_text("utf-8", errors="ignore").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    api_key = values.get("OPENAI_API_KEY", "")
    if not api_key:
        return None
    provider = values.get("API_PROVIDER", "").strip().lower() or suggest_provider_from_key(api_key) or "openai"
    preset = PRESETS.get(provider, PRESETS["openai"])
    return ProviderSettings(
        provider=provider,
        api_key=api_key,
        text_model=values.get("OPENAI_TEXT_MODEL", preset.get("text_model", "")),
        image_model=values.get("OPENAI_IMAGE_MODEL", preset.get("image_model", "")),
        base_url=values.get("OPENAI_BASE_URL", preset.get("base_url", "")),
        image_endpoint=values.get("IMAGE_ENDPOINT", preset.get("image_endpoint", "")),
        image_quality=values.get("OPENAI_IMAGE_QUALITY", "medium"),
    )


def load_settings() -> ProviderSettings:
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    if not SETTINGS_PATH.exists():
        legacy = _legacy_env_settings()
        if legacy:
            return legacy
        return ProviderSettings()
    try:
        raw = json.loads(SETTINGS_PATH.read_text("utf-8"))
        allowed = {k: v for k, v in raw.items() if k in ProviderSettings.__dataclass_fields__}
        return ProviderSettings(**allowed)
    except Exception:
        return ProviderSettings()


def save_settings(settings: ProviderSettings) -> None:
    """Atomically persist local settings and keep the API key owner-readable only."""
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(settings), ensure_ascii=False, indent=2), "utf-8")
    try:
        tmp.chmod(0o600)
    except OSError:
        pass
    tmp.replace(SETTINGS_PATH)
    try:
        SETTINGS_PATH.chmod(0o600)
    except OSError:
        pass
