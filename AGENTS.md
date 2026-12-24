# AudioGen

Отвечай и задавай вопросы на русском. Тексты интерфейса тоже пиши на русском.

## Проверки из корня проекта (PowerShell)

- Установи зависимости проекта и Ruff командой `uv sync`.
- **Перед запуском любых тестов** выполни `uv run ruff check .`. Запускай тесты только после успешной проверки. Если Ruff нашёл ошибки, исправь их и повтори проверку.
- Все тесты, включая проверки бенчмарков: `uv run python -m unittest discover -s tests`. Только восстановление очереди: `uv run python -m unittest tests.test_queue_resume`.
- `uv run python -m unittest tests.test_ui` пропускает браузерную проверку, пока `$env:AUDIOGEN_CHROME` не указывает на `chrome.exe`.
- Проверить разбиение текста и паузы без GPU и весов: `uv run python neural.py preview demo.fb2`.

## Что учитывать при изменениях

- Разбор FB2 в `audiogen.py` общий для Windows-конвертера, `neural.py` и студии. Путь от текста до WAV описан в `PROJECT.md`.
- `studio.py` при запуске восстанавливает очередь из SQLite. Для изолированной проверки задай `DATA_DIR` до запуска: по умолчанию студия использует `output/studio` в текущем каталоге.
- `studio_app/projects.py` загружает ручные правки из `state.json` и готовит строки только при создании проекта. Изменения нормализации проверяй на новой главе или в чистом `DATA_DIR`.
- Vue работает без сборки: `studio.html` в корне, модули и стили в `static/`. При добавлении файлов проверь `ASSETS` в `studio_app/server.py` и перезапусти сервер: список формируется при импорте.
- При обновлении Vue синхронно меняй локальную копию, URL CDN и SHA-384 в `static/vue.js`, а также путь в `tests/test_studio.py`.
- `reader`, `studio`, `preview` и `download` используют общий образ `audiogen:qwen`. После правок кода или UI пересобери его: `docker compose build reader`. Для новых файлов проверь и `.dockerignore`, и `COPY` в `Dockerfile`.

## Superpowers
- Не используй git worktrees
- Всегда используй subagents режим для параллельных задач
- Workflow по этапам brainstorming → writing-plans → subagents → реализация → debugging → verification