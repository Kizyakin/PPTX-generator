# Milestone Template Generator — Stable Merge 0.5

Локальный генератор PowerPoint-template под workflow Starlink.

## User flow

1. Вставить API key прямо на главном экране и выбрать/автоопределить preset.
2. Загрузить название бренда, сайт, логотип, 2–4 продукта и комментарий.
3. Проверить/исправить палитру из 6 цветов.
4. Выбрать любые версии: **Light / Dark / Glassmorphism**.
5. Нажать Generate.
6. Получить один PPTX или ZIP с несколькими PPTX.

Для каждой выбранной версии генерируется собственный комплект:

`Opening → Divider → Closing → [BRAND]_template_[variant].pptx`

## API presets

В UI заранее доступны редактируемые presets:

- OpenAI · GPT Image
- OpenRouter · Image API
- Qwen · Alibaba Model Studio
- Google Gemini · Gemini image generation
- xAI · Grok Imagine
- Custom · OpenAI-compatible

Ключ можно менять **без перезапуска приложения**.

Некоторые форматы ключей можно распознать локально без запроса в интернет. Если ключ нельзя однозначно сопоставить с известным provider, UI создаёт временный `Custom · ****` preset. Когда ключ меняется, этот временный preset удаляется. Generic `sk-...` намеренно не угадывается: такой префикс используют несколько провайдеров.

Все URL и model names можно вручную изменить в **Расширенных API настройках**.

> Важно: произвольная строка API key сама по себе не содержит endpoint/model. Для неизвестного provider приложение создаёт Custom preset, но нужно один раз указать его Base URL и Image model/endpoint.

## Логотип

Логотип:

1. нормализуется в PNG;
2. локально анализируется;
3. удаляется только фон, соединённый с внешними краями изображения;
4. внутренние белые/светлые элементы логотипа сохраняются;
5. края слегка feather-ятся, чтобы убрать белый halo;
6. прозрачный PNG вставляется в существующий Layout 1 с исходными размерами/позицией.

Это работает для PNG/JPG/SVG и не требует отдельного AI-запроса для удаления фона.

## PowerPoint

Приложение **не пересобирает** PowerPoint с нуля. Оно патчит `app/templates/base_template.pptx`, поэтому сохраняются:

- Slide Master;
- 14 существующих layouts;
- графики;
- таблицы;
- мокапы;
- editable PowerPoint elements.

Меняются:

- Accent1…Accent6 в theme;
- картинка палитры на Master;
- opening background;
- очищенный client logo;
- divider background;
- closing background.

Divider и Closing развязаны: Layout 14 получает отдельный generated media file.

## Запуск на macOS Ventura

Нужен Python 3.11+.

```bash
python3 --version
```

Дважды кликни `run.command`.

При первом запуске он создаст `.venv`, установит зависимости и откроет:

`http://127.0.0.1:8000`

API key больше не нужно прописывать в `.env`: он вставляется в UI и локально сохраняется в:

`data/provider_settings.json`

Не публикуй этот файл и не отправляй API key в чат.

## Структура

```text
app/
  main.py
  ai.py
  provider_settings.py
  logo_cleaner.py
  palette.py
  pptx_patch.py
  static/index.html
  templates/base_template.pptx

data/
run.command
requirements.txt
```

## Что проверено в MVP 0.4

- Python syntax/compile для всего app;
- создание временного Custom preset и fingerprint ключа;
- распознавание Google/OpenAI project key patterns;
- удаление белого фона у тестового logo с сохранением alpha;
- сборка patched PPTX;
- целостность ZIP/XML структуры итогового `.pptx`.

Полный реальный сетевой smoke-test всех AI providers должен выполняться уже на твоём Mac с твоими ключами/биллингом, потому что ключи и доступ к моделям индивидуальны.


## MVP 0.4 — model catalogue & pricing
- Added WaveSpeed provider preset.
- For WaveSpeed, the app loads current image-to-image models and `base_price` from `GET /api/v3/models`.
- Image model can be selected from the UI catalogue; model ID remains editable manually.
- Before generation the UI estimates base generation cost: 3 image runs × selected Light/Dark/Glassmorphism variants.
- The estimate is intentionally marked approximate because provider parameters/resolution can change the final charge.


## Stable Merge 0.5 — что объединено и исправлено

Эта сборка основана на более функциональной MVP 0.4 и сохраняет совместимость с MVP 0.1.

- сохранены Light / Dark / Glassmorphism, очистка логотипа, editable PowerPoint patching, смена API key из UI и каталог WaveSpeed;
- возвращён OpenRouter как отдельный preset;
- старые настройки из `.env` автоматически подхватываются, если новый `data/provider_settings.json` ещё не создан;
- запись API-настроек сделана атомарной, локальный файл ключа получает права `0600` там, где ОС это поддерживает;
- исправлен WaveSpeed media upload: поддерживается актуальный `data.download_url` и старый `data.url`;
- для WaveSpeed отключён слепой повтор task-creation POST, чтобы не создавать дублирующие платные predictions;
- xAI ограничен тремя reference images на запрос;
- OpenRouter image-to-image использует dedicated `/images` API и `input_references`;
- все provider/model/endpoint поля по-прежнему можно вручную изменить в UI.
