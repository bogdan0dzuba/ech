# Разработка Echo AI

Python 3.14 (пакет Ubuntu 26.04: https://packages.ubuntu.com/resolute/python3), Node.js 24 в облаке, PostgreSQL 18 в тестах. Рабочие данные и секреты в CI не используются.

## Проверки

Из app: python -m pip install --require-hashes -r requirements.lock -r requirements-test.lock; ruff check .; pytest -q. Для миграций требуется отдельная пустая PostgreSQL и переменная DATABASE_URL; затем alembic upgrade head и alembic check. Из web: npm ci; npm run build.

Параллельный запуск, как в CI: `pytest -q -n 4 --dist loadfile` (pytest-xdist). Нужны `ECHO_TESTS_ALLOW_TRUNCATE=1` и мигрированная база в `DATABASE_URL`: каждый процесс копирует ее в свою базу `<имя>_gwN` (`tests/conftest.py`) и удаляет в конце. Без `-n` тесты идут подряд в самой базе из `DATABASE_URL`.

Типы Python (задание CI `backend: типы`, только в PR): `scripts/dev_check.py` проверяет их сам. Отдельный запуск без него: из корня, в окружении с `app/requirements.lock` и `app/requirements-types.lock` (mypy на сервер не ставится), `git fetch origin main && python3 -I scripts/mypy_baseline.py`. mypy проходит по вашему дереву и по общему предку с main и падает только на ошибках, которых там нет; старые ошибки не мешают, файла с ними нет. Проход занимает два прогона mypy, около 40 с. После обновления `requirements.lock` перегенерировать и два других файла (команды ниже).

На сервер едет только `requirements.lock`; pytest, pytest-xdist и ruff лежат отдельно, в `requirements-test.lock`, поэтому их обновление окружение сервера не меняет и ручного выката не требует. Код сервера берет только пакеты из `requirements.lock` (`tests/test_server_packages.py`).

Файлы зависимостей генерируются только при согласованном обновлении, `python3 -I scripts/update_deps.py python` из корня делает все три сразу: uv pip compile --python-version 3.14 --generate-hashes requirements.in -o requirements.lock, затем то же с `-c requirements.lock` для requirements-test.in и requirements-types.in (из app); npm install --package-lock-only --ignore-scripts (из web). Фиксация получена на облачных раннерах, а не вручную. CI использует lock-файлы без перегенерации.

В рабочем окружении ECHO_VERSION должен быть равен SHA релиза. Эндпоинт /health не раскрывает секретов. Базовая миграция создает только инфраструктуру учета версий Alembic; продуктовая схема будет добавлена отдельной задачей.

## Вход через Яндекс ID (docs/CABINET.md)

Переменные окружения (на сервере в secrets.env, в репозиторий не попадают): `DATABASE_URL`, `YANDEX_CLIENT_ID`, `YANDEX_CLIENT_SECRET`, `OAUTH_STATE_KEY` (не короче 32 символов). Необязательные: `ECHO_APP_ORIGIN` (по умолчанию https://app.echo-ai.tech), `ECHO_SIGNUP` (closed по умолчанию; allowlist или open включать на сервере только после публикации текстов согласия и оферты), `ECHO_SIGNUP_ALLOWLIST` (логины Яндекса через запятую), `ECHO_CONSENT_VERSION`, `ECHO_COOKIE_SECURE` (0 только для локальных тестов по http).
Запуск службы: `python -m echo_api` (127.0.0.1:8000, журнал доступа выключен в коде: адреса возврата содержат code и state; службу с журналом доступа не запускать).
Тесты с базой очищают таблицы, поэтому требуют `ECHO_TESTS_ALLOW_TRUNCATE=1` и одноразовую базу в `DATABASE_URL`; без этого они пропускаются.

`TOKEN_ENC_KEY` (32 байта в base64url) лежит в отдельном файле `/etc/echo/token.env` (root:echo, 0640), его служба читает вторым `EnvironmentFile`; выдается один раз на сервере, не в репозитории и не в secrets.env, который читает ключ CI. Он шифрует токены Яндекса в таблице connection. Нет ключа: токены не сохраняются, вход проходит с `?connect_error=storage`, подключение отдельно. Потеря ключа делает сохраненные токены нечитаемыми: клиенты подключаются заново.
