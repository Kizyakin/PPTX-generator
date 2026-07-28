# Render stability notes

This project is prepared for a single-instance Render web service.

## Blueprint

- Runtime: Python, pinned by `.python-version`.
- Build: installs requirements and runs `scripts/regression_test.py`.
- Start: `python -m uvicorn app.main:app --host 0.0.0.0 --port $PORT`.
- Health check: `/api/health` verifies required deployment assets.
- Graceful shutdown: 300 seconds (Render maximum) to reduce interrupted generations during deploys.

## Free Render behavior

Render Free has an ephemeral filesystem and can spin down when idle. The app therefore:

- stores the selected provider/API configuration in browser `localStorage` and restores it to the server after a Render restart;
- keeps the Render instance awake every 8 minutes while an analyzed job exists in the open browser page;
- explains when an analyzed job disappeared after a restart and asks the user to rerun analysis;
- removes server job directories older than 8 hours;
- limits logo uploads to 12 MB and each product image to 30 MB;
- allows only one generation at a time and blocks provider changes while generation is running.

API keys stored in browser localStorage are appropriate only for a trusted, access-controlled workstation. Keep `APP_PASSWORD` enabled on a public Render deployment.

## Recommended Render variables

- `APP_USERNAME` — username for HTTP Basic Auth.
- `APP_PASSWORD` — required for a public deployment; set as a Render secret.
- `DATA_ROOT` — only set when using a paid persistent disk, e.g. `/var/data`.

## Verification

Run locally or in CI:

```bash
python scripts/regression_test.py
python scripts/self_test.py
```

The Render build itself runs the regression test and fails before deployment if the smoke test fails.
