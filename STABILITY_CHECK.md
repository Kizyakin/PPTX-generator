# Stability check

Run after `pip install -r requirements.txt`:

```bash
python scripts/self_test.py
python scripts/regression_test.py
python -m compileall -q app
```

The regression test is offline and does not spend API credits. It covers:
- existing Brand Template generation with Light, Dark and Glassmorphism in one run;
- Production Brief generation without product uploads;
- PPTX/ZIP packaging and PowerPoint readability;
- 16:9 Production Brief and its six visible template/reference slides;
- palette validation;
- API-key isolation when switching providers;
- core API health and input validation.

Live provider tests remain intentionally separate because they require real provider keys and can incur costs.

## Preview / regenerate hardening review
- Preview cache-busting now uses nanosecond file mtimes, so a regenerated slide cannot reuse the same preview URL when two writes happen within one second.
- Regression coverage now verifies Brand Template Opening cascades to Divider + Closing for the same variant only.
- Regression coverage now verifies Production Brief Opening cascades to Content A, Content B, Divider and Closing.
- Asset and download routes are restricted to direct files inside the requested job directory.
