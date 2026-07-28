# Milestone Template Generator — Render deployment

This repository is ready to deploy as a Render Python Web Service.

## Included Render configuration

- `render.yaml` — free-tier Blueprint, no persistent disk.
- `.python-version` — pins Python 3.12.
- Health check: `/api/health`.
- Start command: `python -m uvicorn app.main:app --host 0.0.0.0 --port $PORT`.
- Basic Auth is enabled when `APP_PASSWORD` is set.

## Free tier behavior

The default `render.yaml` uses `plan: free`. Render's free web service filesystem is ephemeral, so settings entered in the UI and generated jobs can disappear after a redeploy/restart. The app itself still works; you may need to enter the provider API key again.

## Persistent storage option

Render persistent disks are available on paid web services. A ready example is included as `render-paid-disk.example.yaml` and uses:

- plan: `starter`
- disk mount: `/var/data`
- `DATA_ROOT=/var/data`

To use it for a brand-new Blueprint, replace `render.yaml` with this example before creating the Blueprint. For an existing Render service, add a disk at `/var/data` and set `DATA_ROOT=/var/data` in Environment.

## Secrets

Never commit `.env`, API keys, or passwords to GitHub. `APP_PASSWORD` is declared with `sync: false`, so Render asks for it during Blueprint creation.

## Render UI/API fix (2026-07-27)

- API provider, API key, image model, image quality and WaveSpeed price are now on the main page.
- Frontend API calls no longer call `response.json()` blindly. Plain-text/HTML 404 responses now show HTTP status and response body instead of `Unexpected token ... is not valid JSON`.
- Provider-side JSON parsing is guarded for WaveSpeed, Qwen, Gemini and OpenRouter.
- `/api/models?provider=...` can show the proper provider catalogue before switching saved providers. WaveSpeed uses the live `/api/v3/models` catalogue after the WaveSpeed key is saved; without a saved key it uses fallback models/prices.
- On Render Free, files under `data/` should be treated as ephemeral. After redeploy/restart, re-enter the API key or attach a persistent disk on a paid plan.

Recommended Render settings:
- Build command: `pip install -r requirements.txt`
- Start command: `python -m uvicorn app.main:app --host 0.0.0.0 --port $PORT`
- Health check: `/api/health`
- Root directory: repository root (the folder containing `requirements.txt` and `render.yaml`)


## Renderful API

В `API настройки` доступен пресет **Renderful · 500+ models**. Ключи `rf_...` распознаются автоматически. После сохранения ключа приложение загружает актуальный каталог `image-to-image` моделей и цены из Renderful API. Генерация использует официальный async flow: upload → `/api/v1/generations` → polling результата.
