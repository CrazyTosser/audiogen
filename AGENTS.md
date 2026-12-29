# AudioGen

Отвечай и задавай вопросы на русском. Тексты интерфейса тоже пиши на русском.

## Обязательный порядок работ

**Любую задачу начинай со спецификации и плана работ. Без обоих документов приступать к реализации запрещено.** Правило действует и для субагентов, включая мелкие исправления, изменения тестов, конфигурации, документации и самих инструкций.

1. Создай или актуализируй спецификацию в `docs/<задача>.md`. Опиши цель, границы задачи, ожидаемый результат и критерии приёмки.
2. На её основе создай или актуализируй план в `docs/<задача>-plan.md`. Добавь ссылку на спецификацию, последовательность шагов и способы проверки результата.
3. Выполняй работы по плану. Если требования или объём работ изменились, сначала обнови спецификацию и план, затем продолжай реализацию.
4. Перед завершением сверь результат с критериями приёмки и сообщи, какие проверки выполнены и что осталось непроверенным.

## Рабочий стенд и тесты

**Все тесты запускай только на стенде `nvidea-stand`.** Это правило распространяется на полный набор, отдельные тесты, браузерные проверки и тесты бенчмарков, в том числе при работе субагентов. Если стенд недоступен, сообщи об этом и не запускай тесты локально или на другой машине.

1. Подключись командой `ssh nvidea-stand`.
2. В начале каждого нового SSH-сеанса выполни в PowerShell `cd G:\audiogen`. При выполнении разовых команд через SSH повторяй переход при каждом подключении.
3. Перед проверками сравни состояние файлов локально и на стенде. В каждой копии с `.jj` используй `jj --no-pager status`, в остальных — `git status --short --untracked-files=all`. Проверь содержимое целевых файлов и не перезаписывай независимые изменения на стенде.
4. Перенеси через `scp` только новые и изменённые файлы задачи в `G:\audiogen`, сохраняя относительные пути. Заранее создай недостающие каталоги. Предварительный коммит и пуш не требуются. Не копируй и не заменяй книги, модели, `.venv`, `output` и пользовательские данные.
5. Сверь SHA-256 переданных файлов с локальными. После этого выполняй команды ниже из корня проекта на стенде.

## Проверки на стенде (PowerShell)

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
- Этапы работы — brainstorming → спецификация → writing-plans → subagents → реализация → debugging → verification

## Version control

When a Jujutsu (.jj) repository is detected:

- Перед операциями с репозиторием используй навык `jujutsu`.
  Закреплённый источник — [danverbraganza/jujutsu-skill, файл jujutsu/SKILL.md](https://github.com/danverbraganza/jujutsu-skill/blob/85a8376a3a0d5cf16ecb9b0fb0f3f48a48ce62c2/jujutsu/SKILL.md).
  SHA-256 исходного файла до адаптации заголовка — `22f51fb5e6f1f96b275e2350a5bb4e4e956e9534ff9f1f96ab6a59836d19a14e`.
- Use `jj` as the primary VCS.
- Use `jj status` instead of `git status`.
- Use `jj diff` instead of `git diff`.
- Use `jj log` instead of `git log`.
- Never use `git add`, `git commit`, `git reset`,
  `git checkout` or `git rebase`.
- Remember that jj automatically tracks working
  copy changes.
- Use `jj new` to create a new change.
- Use `jj describe` to describe a change.
- Preserve existing user changes.
- Do not push or rewrite published history
  without explicit user approval.
- Use Git only for read-only compatibility
  operations when necessary.
