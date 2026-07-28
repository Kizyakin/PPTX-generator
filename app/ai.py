from __future__ import annotations

import base64
import mimetypes
import time
import io
import json
from pathlib import Path

import httpx
from openai import OpenAI
from PIL import Image, ImageOps

from .provider_settings import ProviderSettings, load_settings


def _settings() -> ProviderSettings:
    s = load_settings()
    if not s.api_key:
        raise RuntimeError("API key не задан. Открой «API настройки» в правом верхнем углу.")
    return s


def _openai_client(s: ProviderSettings) -> OpenAI:
    kwargs = {"api_key": s.api_key}
    if s.base_url:
        kwargs["base_url"] = s.base_url.rstrip("/")
    return OpenAI(**kwargs)


def _response_json(response: httpx.Response, provider: str) -> dict:
    try:
        data = response.json()
    except Exception as exc:
        body = response.text.strip().replace("\n", " ")[:500]
        raise RuntimeError(
            f"{provider}: endpoint вернул не JSON (HTTP {response.status_code}): {body or '<empty response>'}"
        ) from exc
    if not isinstance(data, dict):
        raise RuntimeError(f"{provider}: API вернул неожиданный JSON: {str(data)[:500]}")
    return data


def _friendly_http_error(status: int, body: str, provider: str) -> RuntimeError:
    if status == 401:
        return RuntimeError(f"401: ключ не принят провайдером {provider}. Проверь ключ, регион и endpoint.")
    if status == 402:
        return RuntimeError(f"402: провайдер {provider} отклонил запрос по биллингу/кредитам. Проверь баланс и лимиты API.")
    if status == 403:
        return RuntimeError(f"403: у ключа нет доступа к выбранной модели/endpoint у {provider}.")
    if status == 404:
        return RuntimeError(f"404: модель или endpoint у {provider} не найден. Проверь настройки модели и URL.")
    if status == 429:
        return RuntimeError(f"429: превышен rate limit или quota у {provider}.")
    return RuntimeError(f"{status}: ошибка API {provider}: {body[:500]}")


def _gemini_text(s: ProviderSettings, prompt: str) -> str:
    url = f"{s.base_url.rstrip('/')}/models/{s.text_model}:generateContent"
    payload = {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"temperature": 0.3}}
    with httpx.Client(timeout=120.0) as http:
        r = http.post(url, headers={"x-goog-api-key": s.api_key, "Content-Type": "application/json"}, json=payload)
        if r.status_code >= 400:
            raise _friendly_http_error(r.status_code, r.text, "Gemini")
        data = _response_json(r, "Gemini")
    try:
        return data["candidates"][0]["content"]["parts"][0]["text"].strip()
    except Exception as exc:
        raise RuntimeError(f"Gemini вернул неожиданный ответ: {str(data)[:800]}") from exc


def analyze_brand_web(brand_name: str, website: str, site_summary: str = "") -> str:
    s = _settings()
    prompt = f"""
Ты арт-директор презентаций. Опиши только полезные для генерации KV визуальные признаки бренда.
Бренд: {brand_name}
Официальный сайт: {website}
Доступные метаданные/стили сайта: {site_summary}

Нужно коротко, без маркетинговой воды:
1) характер визуального языка;
2) повторяющиеся бренд-элементы/формы/паттерны;
3) материалы, фактуры, свет, фон;
4) что нельзя потерять, чтобы изображение считывалось как этот бренд.
Не предлагай текст внутри изображения.
""".strip()

    if s.provider == "gemini":
        return _gemini_text(s, prompt)

    client = _openai_client(s)
    if s.provider == "openai" and "api.openai.com" in s.base_url:
        response = client.responses.create(model=s.text_model, input=prompt, tools=[{"type": "web_search"}])
        return (response.output_text or "").strip()
    if s.provider == "openrouter":
        try:
            response = client.responses.create(model=s.text_model, input=prompt, tools=[{"type": "openrouter:web_search"}])
            return (response.output_text or "").strip()
        except Exception:
            response = client.chat.completions.create(
                model=s.text_model,
                messages=[{"role": "user", "content": prompt}],
                extra_body={"plugins": [{"id": "web"}]},
            )
            return (response.choices[0].message.content or "").strip()
    if s.provider == "xai":
        try:
            response = client.responses.create(model=s.text_model, input=prompt, tools=[{"type": "web_search"}])
            return (response.output_text or "").strip()
        except Exception:
            pass
    response = client.chat.completions.create(
        model=s.text_model,
        messages=[{"role": "user", "content": prompt}],
        temperature=0.3,
    )
    return (response.choices[0].message.content or "").strip()


def _data_url(path: Path) -> str:
    mime = mimetypes.guess_type(path.name)[0] or "image/png"
    return f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode('ascii')}"


def _qwen_image_edit(s: ProviderSettings, inputs: list[Path], prompt: str, output: Path) -> Path:
    if not s.image_endpoint:
        raise RuntimeError("Для Qwen не задан Image endpoint.")
    refs = inputs[:3]
    content = [{"image": _data_url(p)} for p in refs]
    content.append({"text": prompt})
    payload = {
        "model": s.image_model,
        "input": {"messages": [{"role": "user", "content": content}]},
        "parameters": {"n": 1, "size": "1920*1080", "watermark": False, "prompt_extend": True},
    }
    headers = {"Authorization": f"Bearer {s.api_key}", "Content-Type": "application/json"}
    with httpx.Client(timeout=240.0) as http:
        r = http.post(s.image_endpoint, headers=headers, json=payload)
        if r.status_code >= 400:
            raise _friendly_http_error(r.status_code, r.text, "Qwen")
        data = _response_json(r, "Qwen")
        try:
            image_url = data["output"]["choices"][0]["message"]["content"][0]["image"]
        except Exception as exc:
            raise RuntimeError(f"Qwen вернул неожиданный ответ: {str(data)[:800]}") from exc
        img = http.get(image_url)
        if img.status_code >= 400:
            raise _friendly_http_error(img.status_code, img.text, "Qwen image download")
        output.write_bytes(img.content)
    return output


def _openrouter_image_edit(s: ProviderSettings, inputs: list[Path], prompt: str, output: Path) -> Path:
    endpoint = s.image_endpoint or f"{s.base_url.rstrip('/')}/images"
    payload = {
        "model": s.image_model,
        "prompt": prompt,
        "aspect_ratio": "16:9",
        "resolution": "2K",
        "output_format": "png",
        "input_references": [
            {"type": "image_url", "image_url": {"url": _data_url(p)}} for p in inputs
        ],
    }
    headers = {"Authorization": f"Bearer {s.api_key}", "Content-Type": "application/json"}
    with httpx.Client(timeout=300.0) as http:
        r = http.post(endpoint, headers=headers, json=payload)
        if r.status_code >= 400:
            raise _friendly_http_error(r.status_code, r.text, "OpenRouter")
        data = _response_json(r, "OpenRouter")
    items = data.get("data") or []
    if not items or not items[0].get("b64_json"):
        raise RuntimeError(f"OpenRouter не вернул изображение: {str(data)[:800]}")
    output.write_bytes(base64.b64decode(items[0]["b64_json"]))
    return output


def _gemini_image_edit(s: ProviderSettings, inputs: list[Path], prompt: str, output: Path) -> Path:
    endpoint = s.image_endpoint or "https://generativelanguage.googleapis.com/v1beta/interactions"
    content: list[dict] = [{"type": "text", "text": prompt}]
    # Gemini 3 image models support multiple reference images. Keep all references from this workflow.
    for p in inputs:
        mime = mimetypes.guess_type(p.name)[0] or "image/png"
        content.append({"type": "image", "mime_type": mime, "data": base64.b64encode(p.read_bytes()).decode("ascii")})
    payload = {
        "model": s.image_model,
        "input": content,
        "response_format": {"type": "image", "mime_type": "image/png", "aspect_ratio": "16:9", "image_size": "2K"},
    }
    with httpx.Client(timeout=300.0) as http:
        r = http.post(endpoint, headers={"x-goog-api-key": s.api_key, "Content-Type": "application/json"}, json=payload)
        if r.status_code >= 400:
            raise _friendly_http_error(r.status_code, r.text, "Gemini")
        data = _response_json(r, "Gemini")
    # Interactions API can expose output image directly or inside model_output steps.
    b64 = None
    if isinstance(data.get("output_image"), dict):
        b64 = data["output_image"].get("data")
    if not b64:
        for step in data.get("steps", []):
            if step.get("type") != "model_output":
                continue
            for block in step.get("content", []):
                if block.get("type") == "image" and block.get("data"):
                    b64 = block["data"]
    if not b64:
        raise RuntimeError(f"Gemini не вернул изображение: {str(data)[:1000]}")
    output.write_bytes(base64.b64decode(b64))
    return output


def _openai_compatible_image_edit(s: ProviderSettings, inputs: list[Path], prompt: str, output: Path) -> Path:
    client = _openai_client(s)
    handles = []
    try:
        selected_inputs = inputs[:3] if s.provider == "xai" else inputs
        for p in selected_inputs:
            handles.append(open(p, "rb"))
        kwargs = {"model": s.image_model, "image": handles, "prompt": prompt}
        if s.provider == "openai":
            kwargs.update({"size": "2048x1152", "quality": s.image_quality, "output_format": "png"})
        elif s.provider == "xai":
            # xAI supports the OpenAI client for /images/edits; aspect ratio is passed as extra body.
            kwargs["extra_body"] = {"aspect_ratio": "16:9", "resolution": "2k"}
        else:
            kwargs["size"] = "1920x1080"
        result = client.images.edit(**kwargs)
        item = result.data[0]
        if getattr(item, "b64_json", None):
            output.write_bytes(base64.b64decode(item.b64_json))
        elif getattr(item, "url", None):
            with httpx.Client(timeout=180.0) as http:
                r = http.get(item.url)
                if r.status_code >= 400:
                    raise _friendly_http_error(r.status_code, r.text, s.provider)
                output.write_bytes(r.content)
        else:
            raise RuntimeError("Image API не вернул ни b64_json, ни URL.")
        return output
    finally:
        for h in handles:
            h.close()



def _wavespeed_upload(http: httpx.Client, s: ProviderSettings, path: Path) -> str:
    with open(path, "rb") as f:
        r = http.post(
            "https://api.wavespeed.ai/api/v3/media/upload/binary",
            headers={"Authorization": f"Bearer {s.api_key}"},
            files={"file": (path.name, f, mimetypes.guess_type(path.name)[0] or "image/png")},
        )
    if r.status_code >= 400:
        raise _friendly_http_error(r.status_code, r.text, "WaveSpeed")
    body = _response_json(r, "WaveSpeed upload")
    try:
        data = body.get("data") or {}
        url = data.get("download_url") or data.get("url")
        if not url:
            raise KeyError("download_url")
        return url
    except Exception as exc:
        raise RuntimeError(f"WaveSpeed upload вернул неожиданный ответ: {str(body)[:600]}") from exc


def _wavespeed_model_info(http: httpx.Client, s: ProviderSettings) -> dict:
    r = http.get("https://api.wavespeed.ai/api/v3/models", headers={"Authorization": f"Bearer {s.api_key}"})
    if r.status_code >= 400:
        raise _friendly_http_error(r.status_code, r.text, "WaveSpeed")
    body = _response_json(r, "WaveSpeed models")
    for m in body.get("data", []):
        if (m.get("model_id") or m.get("name")) == s.image_model:
            return m
    raise RuntimeError(f"WaveSpeed: модель {s.image_model} не найдена в текущем каталоге")


def _wavespeed_image_edit(s: ProviderSettings, inputs: list[Path], prompt: str, output: Path) -> Path:
    headers = {"Authorization": f"Bearer {s.api_key}", "Content-Type": "application/json"}
    with httpx.Client(timeout=300.0) as http:
        info = _wavespeed_model_info(http, s)
        schema = None
        for api in (info.get("api_schema") or {}).get("api_schemas", []):
            if api.get("method") == "POST":
                schema = api
                break
        if not schema:
            raise RuntimeError("WaveSpeed: у модели не найден POST schema")
        props = ((schema.get("request_schema") or {}).get("properties") or {})
        uploaded = [_wavespeed_upload(http, s, p) for p in inputs]
        payload: dict = {"prompt": prompt}
        if "images" in props:
            payload["images"] = uploaded
        elif "image_urls" in props:
            payload["image_urls"] = uploaded
        elif "reference_images" in props:
            payload["reference_images"] = uploaded
        elif "image_list" in props:
            payload["image_list"] = uploaded
        elif "image" in props and uploaded:
            payload["image"] = uploaded[0]
        else:
            raise RuntimeError("WaveSpeed: выбранная модель не содержит поддерживаемого image input в schema")
        if "aspect_ratio" in props:
            enum = props["aspect_ratio"].get("enum", []) if isinstance(props["aspect_ratio"], dict) else []
            payload["aspect_ratio"] = "16:9" if not enum or "16:9" in enum else enum[0]
        if "size" in props:
            spec = props["size"] if isinstance(props["size"], dict) else {}
            enum = spec.get("enum", [])
            preferred = next((x for x in ("1920*1080", "1536*864", "1280*720", "1024*576") if x in enum), None)
            if preferred:
                payload["size"] = preferred
            elif spec.get("default"):
                payload["size"] = spec["default"]
        if "resolution" in props:
            spec = props["resolution"] if isinstance(props["resolution"], dict) else {}
            enum = spec.get("enum", [])
            if "2K" in enum: payload["resolution"] = "2K"
            elif "2k" in enum: payload["resolution"] = "2k"
        api_path = schema.get("api_path") or f"/api/v3/{s.image_model}"
        submit_url = (schema.get("server") or "https://api.wavespeed.ai").rstrip("/") + api_path
        r = http.post(submit_url, headers=headers, json=payload)
        if r.status_code >= 400:
            raise _friendly_http_error(r.status_code, r.text, "WaveSpeed")
        body = _response_json(r, "WaveSpeed submit")
        if body.get("code") not in (None, 200):
            raise RuntimeError(body.get("message", "WaveSpeed task submission failed"))
        task = body.get("data", body)
        result_url = (task.get("urls") or {}).get("get") or f"https://api.wavespeed.ai/api/v3/predictions/{task.get('id')}/result"
        deadline = time.monotonic() + 600
        interval = 2.0
        while time.monotonic() < deadline:
            rr = http.get(result_url, headers={"Authorization": f"Bearer {s.api_key}"})
            if rr.status_code >= 400:
                raise _friendly_http_error(rr.status_code, rr.text, "WaveSpeed")
            rb = _response_json(rr, "WaveSpeed result"); data = rb.get("data", rb); status = data.get("status")
            if status == "completed":
                outputs = data.get("outputs") or []
                if not outputs:
                    raise RuntimeError("WaveSpeed completed без outputs")
                first = outputs[0] if isinstance(outputs, list) else outputs
                if isinstance(first, dict): first = first.get("url") or first.get("image")
                img = http.get(first)
                if img.status_code >= 400:
                    raise _friendly_http_error(img.status_code, img.text, "WaveSpeed output")
                output.write_bytes(img.content)
                return output
            if status in {"failed", "cancelled", "timeout"}:
                raise RuntimeError(data.get("error") or f"WaveSpeed task ended with {status}")
            time.sleep(interval); interval = min(8.0, interval + 1.0)
    raise TimeoutError("WaveSpeed: generation timeout")


def _renderful_api_root(s: ProviderSettings) -> str:
    """Return Renderful's documented API root.

    Older builds let users persist full or malformed Renderful endpoints in the
    editable Base URL field. For the Renderful adapter we intentionally ignore
    those stale/custom values so generation, polling and balance checks cannot
    drift to `/generations/uploads`, another host, or another API version.
    """
    return "https://api.renderful.ai/api/v1"


def _renderful_generation_endpoint(s: ProviderSettings) -> str:
    # Renderful uses one documented unified endpoint. Do not trust a stale/custom
    # image_endpoint saved by older builds, because that can silently route requests
    # to a removed path and return a misleading 404.
    return f"{_renderful_api_root(s)}/generations"


def _renderful_encode_reference(path: Path, target_bytes: int, max_side: int = 1600) -> str:
    """Return a compact JPEG data URL that fits roughly within target_bytes.

    Renderful stores the whole generation request in a backend document capped at
    about 1 MiB. Base64 expands binary data by ~33%, so raw local images can make
    an otherwise valid request fail with Firestore INVALID_ARGUMENT. We only
    compress the in-memory reference copy; the user's original file is untouched.
    """
    target_bytes = max(24_000, int(target_bytes))
    with Image.open(path) as src:
        image = ImageOps.exif_transpose(src).convert("RGB")

    # Start from a useful reference resolution and reduce progressively.
    longest = max(image.size)
    if longest > max_side:
        scale = max_side / longest
        image = image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))), Image.Resampling.LANCZOS)

    best = b""
    work = image
    for _ in range(8):
        for quality in (82, 72, 62, 52, 42, 34, 28):
            buf = io.BytesIO()
            work.save(buf, format="JPEG", quality=quality, optimize=True, progressive=True)
            data = buf.getvalue()
            if not best or len(data) < len(best):
                best = data
            if len(data) <= target_bytes:
                encoded = base64.b64encode(data).decode("ascii")
                return f"data:image/jpeg;base64,{encoded}"
        if max(work.size) <= 420:
            break
        work = work.resize((max(1, round(work.width * 0.78)), max(1, round(work.height * 0.78))), Image.Resampling.LANCZOS)

    encoded = base64.b64encode(best).decode("ascii")
    return f"data:image/jpeg;base64,{encoded}"


def _renderful_payload(s: ProviderSettings, inputs: list[Path], prompt: str) -> dict:
    # Keep substantial headroom below Renderful's observed 1,048,576-byte backend
    # document limit for task metadata, status fields and provider-side wrapping.
    max_json_bytes = 760_000
    refs = inputs[:10]
    if not refs:
        raise RuntimeError("Renderful image-to-image: нет reference images")

    # Base64 costs ~4/3 of the JPEG bytes. Allocate a shared binary budget so the
    # total request stays bounded even with many references.
    prompt_overhead = len(prompt.encode("utf-8")) + 12_000
    binary_budget = max(180_000, int((max_json_bytes - prompt_overhead) * 0.72))
    per_image = max(32_000, binary_budget // len(refs))
    references = [_renderful_encode_reference(p, per_image) for p in refs]

    payload = {
        "type": "image-to-image",
        "model": s.image_model,
        "prompt": prompt,
        "images": references,
    }

    # Measure actual JSON bytes. If metadata/encoding still pushes us over budget,
    # recompress all references more aggressively until the request is safe.
    for _ in range(5):
        actual = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        if actual <= max_json_bytes:
            return payload
        per_image = max(22_000, int(per_image * 0.72))
        references = [_renderful_encode_reference(p, per_image, max_side=1280) for p in refs]
        payload["images"] = references

    actual = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    if actual > max_json_bytes:
        raise RuntimeError(
            f"Renderful: reference payload слишком большой даже после оптимизации ({actual:,} bytes; "
            f"безопасный предел {max_json_bytes:,} bytes). "
            "Уменьши число референсов или используй более лёгкие изображения."
        )
    return payload

def _renderful_image_edit(s: ProviderSettings, inputs: list[Path], prompt: str, output: Path) -> Path:
    base = _renderful_api_root(s)
    generation_endpoint = _renderful_generation_endpoint(s)
    headers = {"Authorization": f"Bearer {s.api_key}", "Content-Type": "application/json"}
    with httpx.Client(timeout=120.0) as http:
        payload = _renderful_payload(s, inputs, prompt)
        references = payload["images"]
        r = http.post(generation_endpoint, headers=headers, json=payload)
        if r.status_code >= 400 and r.status_code in {400, 422}:
            # Some single-reference models use a singular image field. Retry only
            # validation failures, before any task ID can have been created.
            if len(references) == 1:
                variants = [
                    {"type": "image-to-image", "model": s.image_model, "prompt": prompt, "image": references[0]},
                    {"type": "image-to-image", "model": s.image_model, "prompt": prompt, "image_url": references[0]},
                ]
                for alt in variants:
                    r = http.post(generation_endpoint, headers=headers, json=alt)
                    if r.status_code < 400:
                        break
        if r.status_code >= 400:
            detail = r.text[:900].strip()
            if r.status_code in {400, 413, 422}:
                raise RuntimeError(
                    "Renderful отклонил reference image payload. "
                    f"Модель: {s.image_model}. Endpoint: {generation_endpoint}. "
                    "Приложение передало локальные изображения напрямую как data URL, "
                    "поскольку публичного /uploads endpoint у Renderful нет. "
                    f"Ответ Renderful: {detail}"
                )
            raise _friendly_http_error(r.status_code, r.text, "Renderful")
        task = _response_json(r, "Renderful submit")
        task_data = task.get("data") if isinstance(task.get("data"), dict) else task
        task_id = task_data.get("id") or task_data.get("generation_id") or task.get("id")
        if not task_id:
            raise RuntimeError(f"Renderful submit вернул неожиданный ответ: {str(task)[:700]}")

        interval = 3.0
        deadline = time.time() + 360
        while time.time() < deadline:
            rr = http.get(f"{base}/generations/{task_id}", headers={"Authorization": f"Bearer {s.api_key}"})
            if rr.status_code >= 400:
                raise _friendly_http_error(rr.status_code, rr.text, "Renderful")
            result = _response_json(rr, "Renderful result")
            data = result.get("data") if isinstance(result.get("data"), dict) else result
            status = str(data.get("status") or "").lower()
            if status == "completed":
                outputs = data.get("outputs") or data.get("output") or data.get("results") or []
                if isinstance(outputs, str):
                    outputs = [outputs]
                if isinstance(outputs, dict):
                    outputs = outputs.get("urls") or outputs.get("images") or [outputs.get("url")]
                url = next((x.get("url") if isinstance(x, dict) else x for x in outputs if x), None)
                if not url:
                    raise RuntimeError("Renderful completed без output URL")
                img = http.get(str(url), timeout=120.0)
                if img.status_code >= 400:
                    raise _friendly_http_error(img.status_code, img.text, "Renderful output")
                output.write_bytes(img.content)
                return output
            if status in {"failed", "cancelled", "canceled"}:
                raise RuntimeError(data.get("error") or data.get("message") or f"Renderful task ended with {status}")
            time.sleep(interval)
            interval = min(8.0, interval + 1.0)
    raise TimeoutError("Renderful: generation timeout")


def _image_edit(inputs: list[Path], prompt: str, output: Path) -> Path:
    s = _settings()
    if s.provider == "qwen":
        return _qwen_image_edit(s, inputs, prompt, output)
    if s.provider == "openrouter":
        return _openrouter_image_edit(s, inputs, prompt, output)
    if s.provider == "gemini":
        return _gemini_image_edit(s, inputs, prompt, output)
    if s.provider == "wavespeed":
        return _wavespeed_image_edit(s, inputs, prompt, output)
    if s.provider == "renderful":
        return _renderful_image_edit(s, inputs, prompt, output)
    return _openai_compatible_image_edit(s, inputs, prompt, output)


def image_edit_with_retry(inputs: list[Path], prompt: str, output: Path, attempts: int = 2) -> Path:
    # WaveSpeed task submission is asynchronous. Retrying the whole POST after an ambiguous
    # connection failure can create a second billable prediction, so never blindly replay it.
    if _settings().provider in {"wavespeed", "renderful"}:
        attempts = 1
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            return _image_edit(inputs, prompt, output)
        except Exception as exc:
            last = exc
            code = getattr(exc, "status_code", None)
            text = str(exc)
            transient = code in (429, 500, 502, 503, 504) or any(x in text for x in ["429:", "500:", "502:", "503:", "504:"])
            if not transient or attempt == attempts - 1:
                raise
            time.sleep(2 + attempt * 2)
    assert last
    raise last


def test_provider(settings: ProviderSettings) -> dict:
    if not settings.api_key:
        raise RuntimeError("Введи API key")
    try:
        if settings.provider == "wavespeed":
            with httpx.Client(timeout=30.0) as http:
                r = http.get("https://api.wavespeed.ai/api/v3/models", headers={"Authorization": f"Bearer {settings.api_key}"})
                if r.status_code >= 400:
                    raise _friendly_http_error(r.status_code, r.text, "WaveSpeed")
                body = _response_json(r, "WaveSpeed models")
                if body.get("code") != 200:
                    raise RuntimeError(body.get("message", "WaveSpeed connection failed"))
            return {"ok": True, "message": f"WaveSpeed подключён · доступно моделей: {len(body.get('data', []))}"}
        if settings.provider == "renderful":
            with httpx.Client(timeout=30.0) as http:
                r = http.get(
                    f"{_renderful_api_root(settings)}/account/balance",
                    headers={"Authorization": f"Bearer {settings.api_key}"},
                )
                if r.status_code >= 400:
                    raise _friendly_http_error(r.status_code, r.text, "Renderful")
                body = _response_json(r, "Renderful balance")
            balance = body.get("balance")
            if balance is None and isinstance(body.get("data"), dict):
                balance = body["data"].get("balance") or body["data"].get("credits")
            suffix = f" · баланс: {balance}" if balance is not None else ""
            return {"ok": True, "message": f"Renderful подключён{suffix}"}
        if settings.provider == "gemini":
            text = _gemini_text(settings, "Reply with exactly: OK")
        else:
            client = _openai_client(settings)
            if settings.provider in {"openai", "xai"}:
                try:
                    response = client.responses.create(model=settings.text_model, input="Reply with exactly: OK")
                    text = response.output_text or ""
                except Exception:
                    response = client.chat.completions.create(model=settings.text_model, messages=[{"role": "user", "content": "Reply with exactly: OK"}], max_tokens=8)
                    text = response.choices[0].message.content or ""
            else:
                response = client.chat.completions.create(model=settings.text_model, messages=[{"role": "user", "content": "Reply with exactly: OK"}], max_tokens=8)
                text = response.choices[0].message.content or ""
        return {"ok": True, "message": f"Text API отвечает ({settings.text_model}): {text.strip()[:30] or 'OK'}"}
    except Exception as exc:
        status = getattr(exc, "status_code", None)
        if status:
            raise _friendly_http_error(status, str(exc), settings.provider) from exc
        raise


def _variant_instruction(variant: str) -> str:
    v = variant.lower()
    if v == "light":
        return "LIGHT VERSION: bright, airy, premium, light neutral background, soft natural illumination, retain strong brand accents and sufficient contrast."
    if v == "dark":
        return "DARK VERSION: deep dark neutral background, cinematic controlled lighting, luminous brand accents, premium high contrast, never muddy or underexposed."
    if v == "glassmorphism":
        return "GLASSMORPHISM VERSION: premium translucent frosted-glass layers, subtle refraction and edge highlights, dimensional depth, restrained blur, brand-colored light passing through glass; elegant rather than UI-like."
    return ""


def build_opening_prompt(brand: str, website: str, palette: list[str], notes: str, comment: str, variant: str = "light") -> str:
    return f"""
Create a premium 16:9 opening-slide key visual for the brand {brand}.
Use ALL attached product images as strict product references. Preserve their packaging, proportions, labels, logos and distinctive details as faithfully as possible. Do not invent replacement products.

STYLE VERSION:
{_variant_instruction(variant)}

COMPOSITION — mandatory:
- visually divide the frame into two zones;
- keep the LEFT 42–48% clean, calm and almost empty for editable PowerPoint title text;
- build the product composition only on the RIGHT half;
- products must feel intentionally art-directed, not like a catalog cutout;
- use brand elements around/behind the products without covering important packaging.

BRAND:
Official website: {website}
Palette: {', '.join(palette)}
Visual-language research: {notes}
User comment: {comment or 'none'}

ABSOLUTE RULES:
- NO additional slide typography anywhere in the image; authentic text already printed on the referenced product packaging may remain and should be preserved faithfully;
- NO captions, title blocks, UI, badges, callouts or decorative typography;
- do not add a separate brand logo; PowerPoint adds it later;
- do not place meaningful elements in the left title zone;
- advertising-grade, polished, contemporary, non-stock visual;
- output landscape 16:9.
""".strip()


def build_divider_prompt(brand: str, palette: list[str], notes: str, comment: str, variant: str = "light") -> str:
    return f"""
Transform the attached opening-slide key visual into a 16:9 SECTION DIVIDER for {brand}.
This must clearly belong to the exact same visual system as the reference.
STYLE VERSION: {_variant_instruction(variant)}
- REMOVE all products and packaging completely.
- Preserve the recognizable brand palette, lighting, materials, gradients, shapes, patterns and visual DNA.
- Keep a large CLEAN CENTRAL AREA for an editable PowerPoint section title.
- Brand elements may live around the edges and corners but must not invade the center.
- Elegant, restrained, presentation-ready.
Palette: {', '.join(palette)}
Visual-language notes: {notes}
User comment: {comment or 'none'}
ABSOLUTE RULE: NO TEXT, NO LETTERS, NO NUMBERS, NO LOGOS, NO UI, NO LABELS.
""".strip()


def closing_uses_products(comment: str) -> bool:
    c = comment.lower()
    has_closing = any(x in c for x in ["closing", "закрыва", "финальн", "последн"])
    has_product = any(x in c for x in ["продукт", "упаков", "товар", "product", "pack"])
    return has_closing and has_product


def build_closing_prompt(brand: str, palette: list[str], notes: str, comment: str, include_products: bool, variant: str = "light") -> str:
    product_rule = (
        "Use the additional attached product references in a restrained way around the periphery; keep the center empty."
        if include_products else "Do NOT include any products or packaging."
    )
    return f"""
Transform the attached opening-slide visual into a 16:9 CLOSING SLIDE for {brand}.
It must feel like the same campaign/visual system as the opening and divider.
STYLE VERSION: {_variant_instruction(variant)}
- Preserve brand elements, palette, lighting, textures and materials.
- Keep the CENTRAL AREA extremely clean for editable PowerPoint closing text.
- {product_rule}
- Place decorative brand elements mainly at edges/corners.
Palette: {', '.join(palette)}
Visual-language notes: {notes}
User comment: {comment or 'none'}
ABSOLUTE RULE: NO additional slide text, NO GENERATED LOGOS, NO UI, NO labels/captions outside authentic product packaging.
""".strip()


def build_production_opening_prompt(brand: str, website: str, palette: list[str], notes: str) -> str:
    return f"""
Create a premium 16:9 OPENING SLIDE BACKGROUND for a production brief for the brand {brand}.
The attached image is the official brand logo and may be used ONLY as a visual identity reference. Do not draw, recreate or bake the logo into the background; PowerPoint will place the real editable logo separately.

Official website: {website}
Palette: {', '.join(palette)}
Visual-language research: {notes}

GOAL:
Build a confident agency-grade branded environment, not a generic advertising KV. Extract recognizable shapes, geometry, materials, gradients, patterns and spatial behavior from the brand language.

COMPOSITION:
- keep a calm title/logo zone in the upper-left area;
- use brand elements to create depth and hierarchy, mainly around the perimeter and on the right side;
- no products unless they are abstracted as non-identifiable brand materials/shapes;
- presentation-ready, contemporary, editorial, non-stock;
- enough negative space for future editable PowerPoint text.

ABSOLUTE RULES:
NO TEXT, NO LETTERS, NO NUMBERS, NO GENERATED LOGO, NO UI, NO CAPTIONS, NO MOCKUP SLIDE FRAMES.
Output landscape 16:9.
""".strip()


def build_production_content_prompt(brand: str, palette: list[str], notes: str, version: int) -> str:
    layout = (
        "CONTENT A: keep roughly 60–65% of the slide visually quiet for dense editable text/tables; concentrate branded elements on the right edge and corners."
        if version == 1 else
        "CONTENT B: create an alternate composition with a larger visual zone and about 45–50% calm space for editable text; move branded elements to a different side/axis than Content A."
    )
    return f"""
Transform the attached opening background into a 16:9 CONTENT SLIDE BACKGROUND for {brand}.
It must feel like the SAME production-brief design system, but it cannot be a duplicate of the opening slide.
{layout}
Palette: {', '.join(palette)}
Visual-language notes: {notes}

Keep brand shapes/materials subtle enough that real production information, tables, scripts and technical requirements can be placed on top.
ABSOLUTE RULES: NO TEXT, NO LETTERS, NO NUMBERS, NO LOGOS, NO UI, NO PRODUCTS, NO FAKE CHARTS.
""".strip()


def build_production_divider_prompt(brand: str, palette: list[str], notes: str) -> str:
    return f"""
Transform the attached opening background into a 16:9 SECTION DIVIDER for a {brand} production brief.
Use the same brand DNA, palette and material language but make the composition more dramatic and iconic than the content slides.
Keep a very large clean central area for an editable section title. Decorative elements may frame the center from edges/corners.
Palette: {', '.join(palette)}
Visual-language notes: {notes}
ABSOLUTE RULES: NO TEXT, NO LETTERS, NO NUMBERS, NO GENERATED LOGO, NO UI.
""".strip()


def build_production_closing_prompt(brand: str, palette: list[str], notes: str) -> str:
    return f"""
Transform the attached opening background into a 16:9 CLOSING SLIDE for a {brand} production brief.
It must feel like the visual conclusion of the same deck: cleaner and more resolved, with a calm central zone for the real brand logo that PowerPoint will place separately.
Keep recognizable brand elements mainly around the perimeter. Do not introduce new visual metaphors.
Palette: {', '.join(palette)}
Visual-language notes: {notes}
ABSOLUTE RULES: NO TEXT, NO LETTERS, NO NUMBERS, NO GENERATED LOGO, NO UI, NO PRODUCTS.
""".strip()
