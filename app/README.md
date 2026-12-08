# Разработка Echo AI

Python 3.14 (пакет Ubuntu 26.04: https://packages.ubuntu.com/resolute/python3), Node.js 24 в облаке, PostgreSQL 18 в тестах. Рабочие данные и секреты в CI не используются.

## Проверки

Из app: python -m pip install --require-hashes -r requirements.lock; ruff check .; pytest -q. Для миграций требуется отдельная пустая PostgreSQL и переменная DATABASE_URL; затем alembic upgrade head и alembic check. Из web: npm ci; npm run build.

Файлы зависимостей генерируются только при согласованном обновлении: uv pip compile --python-version 3.14 --generate-hashes requirements.in -o requirements.lock (из app), npm install --package-lock-only --ignore-scripts (из web). Фиксация получена на облачных раннерах, а не вручную. CI использует lock-файлы без перегенерации.

В рабочем окружении ECHO_VERSION должен быть равен SHA релиза. Эндпоинт /health не раскрывает секретов. Базовая миграция создает только инфраструктуру учета версий Alembic; продуктовая схема будет добавлена отдельной задачей.
