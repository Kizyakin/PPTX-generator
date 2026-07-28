# Stable merge 0.5

Итог сравнения двух загруженных версий.

## База
В качестве основы взята MVP 0.4, потому что она содержит больше пользовательского функционала. Из MVP 0.1 перенесены полезные совместимые решения, которые не должны исчезать при обновлении.

## Сохранённый функционал
- анализ бренда и палитра из 6 цветов;
- загрузка логотипа и 2–4 продуктов;
- генерация Opening / Divider / Closing;
- патч исходного PPTX без пересборки Slide Master и layouts;
- Light / Dark / Glassmorphism;
- очистка фона логотипа;
- API key из UI без перезапуска;
- OpenAI, Qwen, Gemini, xAI, WaveSpeed, Custom;
- OpenRouter возвращён из старой версии;
- WaveSpeed model catalogue и примерная стоимость;
- ручное редактирование model/base URL/image endpoint.

## Исправления стабильности
1. WaveSpeed upload теперь читает `download_url` и совместим со старым `url`.
2. WaveSpeed task POST не повторяется целиком при transient error, чтобы не создавать дублирующий платный prediction.
3. Старый `.env` автоматически мигрируется в новую схему настроек.
4. Настройки сохраняются атомарно; файл с ключом получает права 0600, где это поддерживается.
5. xAI получает максимум 3 reference images.
6. OpenRouter использует dedicated Image API с `input_references`; web search работает через Responses server tool с fallback на web plugin.
7. Generic `sk-...` по-прежнему не угадывается как OpenAI: пользователь выбирает provider вручную, что безопаснее для Qwen/OpenRouter-compatible ключей.

## Проверки
- `python -m compileall app scripts` — OK;
- `scripts/self_test.py` (PPTX patch integrity) — OK;
- smoke-test key detection — OK;
- smoke-test logo cleanup — OK;
- FastAPI health/detect routes — OK.

Реальные сетевые вызовы провайдеров не выполнялись: для них нужны пользовательские API keys, billing и региональные доступы.

## 0.6.0 — Production Brief mode
- Added start-mode selector: Brand Template / Production Brief.
- Production Brief inputs are limited to brand name, official website and logo.
- Production Brief output: 1 visible master/design-system slide + Opening + 2 Content layouts + Divider + Closing.
- Production Brief does not use Light/Dark/Glassmorphism variants.
- Added automatic 5-background generation pipeline for Production Brief.
- Added embedded Milestone light/dark logo assets; master uses Milestone branding + six-color palette.
- Palette controls now include native color-picker controls plus synchronized HEX inputs.
- Brand Template behavior remains unchanged, including product references and variant selection.

## Renderful payload-size fix
- Renderful image-to-image references are compacted in memory before submission.
- The final JSON payload is measured and kept under a conservative 760 KB safety budget to avoid the provider backend 1 MiB task-document limit.
- Original uploaded files are never modified.
- Renderful connection test now uses the documented `/api/v1/account/balance` endpoint instead of the removed/non-public `/models` endpoint.

## Renderful reference URL fix (v4)
- Replaced Renderful `data:` URL reference images with temporary public JPEG URLs served by the app.
- Uses `PUBLIC_BASE_URL` when provided, otherwise Render's automatic `RENDER_EXTERNAL_URL` / `RENDER_EXTERNAL_HOSTNAME`.
- Added an unguessable, time-limited `/api/renderful-ref/{token}.jpg` route, exempt from Basic Auth only for these generated references.
- This addresses downstream `File type not supported` errors from Seedream 4.5 Edit Sequential while keeping originals untouched.
