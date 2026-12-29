# Ядро

Назначение: Запуск API, настройки, база и модели, шифрование, предел запросов, остановка фоновых процессов клиента.
Сервер: `__init__` `__main__` `main` `routers` `route_tools` `api_routes` `config` `database` `db_probe` `models` `crypto` `rewrap` `body_limit` `source_limit` `gateway` `service_hold` `backup_check` `admin_engine_routes` `assets/`
Кабинет: `App*` `main*` `api/` `ui/` `styles*` `admin/v10-business.css` `admin/EngineStatus*` `config*` `errors*` `appVersion*` `VersionWatch*` `change*` `brand*` `saveBlob*` `domain*` `domain/` `generated/` `qr/` `styles/` `test-setup*` `vite-env*`
Документы: `CABINET.md` `ARCHITECTURE.md` `DATA-INTEGRITY.md` `BACKUP.md` `DESIGN-SYSTEM.md`
Тесты: `test_body_*` `test_database_cleanup` `test_db_turn` `test_enc_coverage` `test_health` `test_rate_limit` `test_schema_isolation` `test_migrations_expanding` `test_routers` `test_route_tools` `test_backup_check` `test_admin_engine` `test_stable_text` `test_service_hold*`

Входы: `python -m echo_api` (`__main__`), приложение FastAPI в `main.py`: маршруты подключает обход пакета (`routers.py`): объявленный `router` или `*_router` виден сам, вложенный называется `subrouter`. Ответ без кэша и поиск клиента по номеру из адреса: `route_tools.py`, свою копию в модуле не заводить.

Не ломать:
- Клиентская таблица обязана иметь `client_id NOT NULL`, схема меняется только миграцией в `app/migrations`.
- Ключ `TOKEN_ENC_KEY` только из окружения: не из базы и не из репозитория.
- Журнал доступа службы выключен: в адресах возврата входа есть `code` и `state`.
