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
