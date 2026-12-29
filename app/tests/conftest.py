import os

import pytest
from fastapi.testclient import TestClient
from helpers import FakeGateway
from shard_distribution import shard_files, test_counts
from shard_timing import ShardTimings
from sqlalchemy import event, text
from sqlalchemy.engine import Engine

from echo_api import site_check, token_health
from echo_api.gateway import get_gateway
from echo_api.main import app
from echo_api.models import Base
from echo_api.publishing.restore_guard import IDENTITY_SQL

# Весь код загружен до тестов. Проверка токенов сама загружает все модули (_preload), а ее тесты в это время
# подменяют database.session_factory: модуль, загруженный впервые там, запоминал подмену, и следующий тест падал.
token_health._preload()

GUARD_ROW = ("INSERT INTO publisher_guard (id, db_identity, hold_reason, alert_pending, release_note, updated_at) "
             "SELECT 1, %s, '', false, '', now()" % IDENTITY_SQL)


@pytest.fixture
def dated_tariffs(monkeypatch):
    """Клиент, у которого статьи уже выходили: срок тарифа идет с выбранной даты, а не с первой статьи (решение
    1409, проверяет test_package_first_article)."""
    monkeypatch.setattr("echo_api.service_package.site_published", lambda *a: True)


def pytest_configure(config):
    config.addinivalue_line("markers", "send_hours: тест проверяет настоящие часы отправки публикатора (решение 1581)")
    config.addinivalue_line("markers", "real_mfa: тест проверяет настоящую проверку кода TOTP админа (Issue #64)")
    _worker_database(config)
    report = os.getenv("ECHO_TEST_SHARD_REPORT")
    if report and not hasattr(config, "workerinput"):
        config.pluginmanager.register(ShardTimings(report), "echo-shard-timings")
    if os.getenv("ECHO_TEST_LOCK_ORDER"):
        import lock_order
        lock_order.register(config, os.environ["ECHO_TEST_LOCK_ORDER"])


def _worker_database(config):
    """Параллельный запуск (pytest -n, pytest-xdist): у каждого воркера своя база, копия мигрированной базы из
    DATABASE_URL (CREATE DATABASE ... TEMPLATE). Тесты очищают таблицы и держат advisory-блокировки в базе, в общей
    базе воркеры мешали бы друг другу. Без -n (и в мастер-процессе xdist) ничего не меняется. Как и фикстура db,
    работает только при ECHO_TESTS_ALLOW_TRUNCATE=1: чужую базу копировать и удалять нельзя."""
    worker = getattr(config, "workerinput", {}).get("workerid")
    base = os.getenv("DATABASE_URL")
    if not worker or not base or os.getenv("ECHO_TESTS_ALLOW_TRUNCATE") != "1":
        return
    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url

    url = make_url(base)
    name = "%s_%s" % (url.database, worker)
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text("SELECT pg_advisory_lock(7351001)"))  # копии из одного шаблона по очереди
        try:
            c.execute(text('DROP DATABASE IF EXISTS "%s" WITH (FORCE)' % name))
            c.execute(text('CREATE DATABASE "%s" TEMPLATE "%s"' % (name, url.database)))
        finally:
            c.execute(text("SELECT pg_advisory_unlock(7351001)"))
    admin.dispose()
    os.environ["DATABASE_URL"] = url.set(database=name).render_as_string(hide_password=False)
    config._echo_worker_db = (url.set(database="postgres"), name)


def _shard_spec(spec):
    """«k/n» -> (k, n), 1 <= k <= n. Ошибка в значении это ошибка запуска, а не «ноль тестов прошло»."""
    try:
        k, n = (int(x) for x in spec.split("/"))
    except ValueError:
        raise pytest.UsageError("ECHO_TEST_SHARD должна быть вида k/n, а не «%s»" % spec) from None
    if not 1 <= k <= n:
        raise pytest.UsageError("ECHO_TEST_SHARD: нужно 1 <= k <= n, а не «%s»" % spec)
    return k, n


def _file_of(item):
    return item.nodeid.split("::", 1)[0]


def _my_shard(config):
    """(k, n, файл -> номер части) или None без ECHO_TEST_SHARD. Раскладка по файлам на диске, до импорта тестов."""
    spec = os.getenv("ECHO_TEST_SHARD")
    if not spec:
        return None
    if not hasattr(config, "_echo_shard"):
        k, n = _shard_spec(spec)
        config._echo_shard = (k, n, shard_files(test_counts(config.rootpath, "tests"), n))
    return config._echo_shard


def pytest_ignore_collect(collection_path, config):
    """Часть набора для одной машины CI (ECHO_TEST_SHARD=k/n, .github/workflows/ci.yml, задание backend-part): чужие
    файлы тестов не импортируются: сбор всего набора шел на каждой машине от 30 с. Без переменной ничего не меняется."""
    shard = _my_shard(config)
    if shard and collection_path.name.startswith("test_") and collection_path.suffix == ".py":
        # файл не из раскладки не пропускаем: pytest_collection_modifyitems остановит запуск
        owner = shard[2].get(collection_path.relative_to(config.rootpath).as_posix(), shard[0])
        return True if owner != shard[0] else None
    return None


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config, items):
    # до отбора -k, -m, --deselect: полный список обязан помнить и отобранное, иначе сверка его не заметит
    config._echo_collected = sorted(it.nodeid for it in items)
    shard = _my_shard(config)
    if not shard:
        return
    k, n, owner = shard
    alien = sorted({_file_of(it) for it in items if owner.get(_file_of(it)) != k})
    if alien:
        raise pytest.UsageError("ECHO_TEST_SHARD=%d/%d: файлы не этой части: %s" % (k, n, ", ".join(alien)))
    if not items:
        raise pytest.UsageError("ECHO_TEST_SHARD=%d/%d: части не досталось тестов" % (k, n))
    # раскладка перечисляет файлы от долгих к коротким, так же их берут воркеры (--no-loadscope-reorder в ci.yml):
    # иначе долгий файл с малым числом тестов начинается последним и один держит часть. Внутри файла порядок прежний.
    rank = {f: i for i, f in enumerate(owner)}
    items.sort(key=lambda it: rank[_file_of(it)])


def pytest_collection_finish(session):
    """Отчет части пишется по окончательному списку тестов (после всех хуков отбора), а полный список по собранному до
    отбора: если что-то отберет тесты и там, и там, итог backend будет красным. Полный список
    пишет отдельный запуск с --collect-only без ECHO_TEST_SHARD (ECHO_TEST_FULL_REPORT, задание backend-check).
    Итоговое задание backend сверяет, что части вместе дали ровно полный список (scripts/check_test_shards.py)."""
    if getattr(session.config, "workerinput", {}).get("workerid", "gw0") != "gw0":
        return
    import json

    ids = sorted(item.nodeid for item in session.items)
    shard = _my_shard(session.config)
    full = os.getenv("ECHO_TEST_FULL_REPORT")
    if full and not shard:
        with open(full, "w", encoding="utf-8") as fh:
            json.dump({"full": session.config._echo_collected}, fh, ensure_ascii=False)
    report = os.getenv("ECHO_TEST_SHARD_REPORT")
    if not shard or not report:
        return
    files = {}
    for item in session.items:
        files[_file_of(item)] = files.get(_file_of(item), 0) + 1
    with open(report, "w", encoding="utf-8") as fh:
        json.dump({"shard": shard[0], "of": shard[1], "nodeids": ids, "files": dict(sorted(files.items()))}, fh,
                  ensure_ascii=False)


@event.listens_for(Engine, "checkin")
def _reset_session_settings(dbapi_connection, connection_record):
    """Соединение возвращается в пул без сессионных настроек (SET lock_timeout и т.п.): иначе настройка одного теста
    случайно действует на другой, а порядок файлов при -n другой, чем подряд (приемка PR 594)."""
    try:
        with dbapi_connection.cursor() as cur:
            cur.execute("RESET ALL")
        dbapi_connection.commit()
    except Exception:
        pass  # закрытое или оборванное соединение пул отбросит сам


def pytest_unconfigure(config):
    target = getattr(config, "_echo_worker_db", None)
    if not target:
        return
    from sqlalchemy import create_engine

    admin = create_engine(target[0], isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text('DROP DATABASE IF EXISTS "%s" WITH (FORCE)' % target[1]))
    admin.dispose()


@pytest.fixture(autouse=True)
def clean_limits():
    """Счетчики ограничителя запросов и набор проверенных сессий живут в памяти процесса (Issue #715): каждый тест
    начинает с пустых, иначе быстрые тесты одного процесса складывались бы в один адрес «testclient»."""
    from echo_api import source_limit

    source_limit.shared_counters.reset()
    source_limit.sessions.clear()
    yield


@pytest.fixture(autouse=True)
def mfa_passed(request, monkeypatch):
    """Тесты, написанные до Issue #64, проверяют роли, разделы и свежесть входа, а не второй фактор: для них код
    TOTP считается введенным. Сама проверка кода (и то, что каждый маршрут админки ее требует) проверяется в
    test_admin_totp.py с меткой real_mfa, где эта подмена не действует. Подменяется только функция в тестах:
    код приложения не знает о ней ничего."""
    if request.node.get_closest_marker("real_mfa"):
        return
    from echo_api import mfa

    monkeypatch.setattr(mfa, "check_session", lambda db, user, sess: None)
    monkeypatch.setattr(mfa, "session_ok", lambda db, user, sess: True)


@pytest.fixture(autouse=True)
def publisher_all_day(request, monkeypatch):
    """Публикатор начинает отправки только днем (publish_pace.send_time), а многие тесты берут настоящие часы и ночью
    падали бы. Поэтому часы сняты; само правило проверяют тесты с меткой send_hours, где подмена не действует."""
    if request.node.get_closest_marker("send_hours"):
        return
    from echo_api import publish_pace

    monkeypatch.setattr(publish_pace, "SEND_FROM", 0)
    monkeypatch.setattr(publish_pace, "SEND_TO", 24)


@pytest.fixture(autouse=True)
def alert_channel_file(monkeypatch, tmp_path):
    """Запасной канал оповещений (Issue #628) в тестах во временном каталоге: настоящий файл не трогаем."""
    monkeypatch.setenv("ECHO_ALERT_CHANNEL", str(tmp_path / "alert-channel.env"))


@pytest.fixture(autouse=True)
def site_alerts_silent(monkeypatch):
    """Проверка сайта с открытой формы сообщает команде из отдельного потока: он читал бы базу уже во время следующего
    теста. Сами сообщения проверяет test_audit_alerts.py, он возвращает настоящий модуль."""
    from types import SimpleNamespace

    from echo_api import audit_alerts

    monkeypatch.setattr(audit_alerts, "alerts", SimpleNamespace(send_async=lambda text: None))


@pytest.fixture(autouse=True)
def no_sweepers(monkeypatch):
    """Обходы тесты зовут сами. Поток, поднятый запуском службы, жил бы до конца процесса и через минуту писал в базу
    уже другого теста, поэтому запрет действует и там, где `env` не взят."""
    from echo_api import blog_sweep, dzen_sweep

    monkeypatch.setenv("ECHO_SITE_AUTO_PLAN", "off")  # автозапуск диагностики и его досылка (Issue #439)
    monkeypatch.setenv("ECHO_SITE_SETUP_SWEEP", "off")  # обход настройки сайтов (Issue #1207)
    monkeypatch.setenv("ECHO_PAGE_EDIT_SWEEP", "off")  # обходы страниц (правка, улучшение, объединение)
    monkeypatch.setattr(blog_sweep, "start_sweeper", lambda *a, **k: False)  # Issue #499
    monkeypatch.setattr(dzen_sweep, "start_sweeper", lambda *a, **k: False)  # Issue #1928


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("OAUTH_STATE_KEY", "k" * 40)
    monkeypatch.setenv("YANDEX_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("YANDEX_CLIENT_SECRET", "test-secret-value")
    monkeypatch.setenv("ECHO_COOKIE_SECURE", "0")  # TestClient ходит по http
    monkeypatch.setenv("ECHO_SIGNUP", "open")  # по умолчанию в коде регистрация закрыта
    monkeypatch.setenv("TOKEN_ENC_KEY", "A" * 43)  # 32 нулевых байта в base64url: только для тестов
    from echo_api import repo_reach

    monkeypatch.setattr(repo_reach, "check_later", lambda client_id: None)  # Issue #1584: фон зовут только его тесты
    monkeypatch.setenv("ECHO_FIRST_COLLECT", "off")  # первый сбор после подключения включают только его тесты
    monkeypatch.setenv("ECHO_WM_QUERIES", "0")  # запросы Вебмастера (в коде on, решение 958): только их тесты
    monkeypatch.setenv("ECHO_WM_DETAILS", "off")  # подробности Вебмастера (в коде on, Issue #973): только их тесты
    monkeypatch.setenv("ECHO_FRESH_NUMBERS", "off")  # оперативные числа (фон, первый сбор): только их тесты
    monkeypatch.delenv("ECHO_SIGNUP_ALLOWLIST", raising=False)
    monkeypatch.delenv("ECHO_CONSENT_VERSION", raising=False)


# Все таблицы моделей, включая схему finance (импорт main выше загружает модели). alembic_version в моделях нет:
# сведения о миграциях остаются. Таблицу из миграции без модели ловит test_database_cleanup.py.
CLEAN_TABLES = tuple(Base.metadata.tables)


def _cleanup_sql(tables):
    """Имена берутся только из моделей и констант тестового набора. Один запрос очищает все таблицы."""
    deletes = " ".join("DELETE FROM %s;" % name for name in tables)
    # TRUNCATE сохраняет прежнюю семантику при запуске под ролью без права менять replication_role.
    return ("DO $cleanup$ BEGIN IF current_setting('is_superuser') = 'on' THEN "
            "PERFORM set_config('session_replication_role', 'replica', true); "
            + deletes + " PERFORM set_config('session_replication_role', 'origin', true); "
            "ELSE TRUNCATE %s CASCADE; END IF; END; $cleanup$" % ", ".join(tables))


@pytest.fixture(autouse=True)
def clean_test_database(request):
    """Очистка до каждого теста нужна и для тестов, открывающих сессии без фикстуры db.

    После теста сессии закрываются своими владельцами. Фиксация нужна перед тестом,
    поскольку приложение открывает независимые соединения и фиксирует данные.
    """
    if not os.getenv("DATABASE_URL") or os.getenv("ECHO_TESTS_ALLOW_TRUNCATE") != "1":
        return
    from echo_api.database import session_factory

    with session_factory()() as s:
        s.execute(text(_cleanup_sql(CLEAN_TABLES)))
        if "db" in request.fixturenames:
            s.execute(text(GUARD_ROW))  # вставляем с обычными триггерами
        s.commit()


@pytest.fixture
def db(env):
    """Сессия разрешенной одноразовой базы; очистка выполняется перед тестом."""
    if not os.getenv("DATABASE_URL") or os.getenv("ECHO_TESTS_ALLOW_TRUNCATE") != "1":
        pytest.skip("нужны DATABASE_URL тестовой базы и ECHO_TESTS_ALLOW_TRUNCATE=1")
    from echo_api.database import session_factory

    with session_factory()() as s:
        yield s
        s.rollback()


@pytest.fixture
def gw():
    g = FakeGateway()
    app.dependency_overrides[get_gateway] = lambda: g
    yield g
    app.dependency_overrides.clear()


@pytest.fixture
def web(db, gw):
    # возврат из Google может сам проверить сайт: в тестах наружу не ходим, сайт «не ответил»
    app.dependency_overrides[site_check.get_prober] = lambda: lambda url: {"status": "unavailable", "reason": "тест"}
    return TestClient(app, follow_redirects=False)


@pytest.fixture
def plain_only(monkeypatch):
    """Очередь сводок и приходы без таблиц: прежние тесты смотрят на простой текст (это и запасной путь, когда
    Telegram таблицу не принял). Сами таблицы, их отказы и неясные исходы проверяет test_notify_tables.py."""
    from echo_api import bank_income
    from echo_api.notify import digest

    original = bank_income.message
    monkeypatch.setattr(digest, "_rich", lambda *a: "")
    monkeypatch.setattr(bank_income, "message", lambda *a, **k: str(original(*a, **k)))


@pytest.fixture
def tg():
    """Поддельный Telegram для тестов бота уведомлений: настоящих запросов нет."""
    from notify_support import FakeTelegram

    return FakeTelegram()


@pytest.fixture
def bot(db, tg):
    """Бот уведомлений настроен (токен в базе зашифрован, webhook установлен поддельным Telegram)."""
    from notify_support import configure_bot

    return configure_bot(db, tg)

