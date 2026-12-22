import os

import pytest
from fastapi.testclient import TestClient
from helpers import FakeGateway
from shard_distribution import shard_files
from shard_timing import ShardTimings
from sqlalchemy import event, text
from sqlalchemy.engine import Engine

from echo_api.gateway import get_gateway
from echo_api.main import app
from echo_api.publishing.restore_guard import IDENTITY_SQL

TABLES = (
    "access_invite_provider, access_invite, "
    "audit_proposal, sales_event, "
    "audit_hit, audit_report, notify_tg_update, notify_report_message, notify_message, notify_link_code, notify_chat, "
    "publisher_guard, content_import_mark, restore_unaccepted, team_alert_chat, "
    "email_challenge, password_attempt, user_password, admin_access, access_grant, platform_setting, "
    "platform_audit_log, platform_secret, "
    "wp_credential, repo_blob_approval, repo_access, tg_channel, vk_channel, channel_autopost, "
    "publication, article_variant, article_media, article, audit_log, "
    "deletion_request, "
    "brief_export, "
    "consent, membership, "
    "user_totp, user_session, oauth_nonce, connection, client_blog, indexnow_submission, "
    "strategy_topic_note, strategy_topic_pin, strategy_topic_review, strategy_topic_ymyl, strategy_topic_veto, "
    "strategy, "
    "strategy_topic_set, "
    "site_index_page, site_index, "
    "company_profile_confirm, company_profile_change, company_profile_draft, company_profile_fact, "
    "company_profile_run, "
    "site_setup_op, site_setup, "
    "site_edit_event, site_edit, site_edit_setting, article_search_day, yandex_qa_day, index_gate, "
    "page_watch, page_watch_page, page_watch_day, page_task, page_edit, page_edit_setting, article_result, "
    "site_traffic_day, site_traffic_state, site_page_window, weekly_report_part, monthly_report_part, weekly_signal, "
    "site_metric_history, service_package, service_plan, ai_bot_visit, ai_bot_collector, "
    "article_window_page, article_window, article_reading_page, article_reading_week, article_day_page, article_day, "
    "ai_probe_spend, ai_probe_answer, ai_probe_run, ai_brand_alias, ai_panel_question, ai_panel, "
    "wm_snapshot, wm_query, site, site_probe, site_plan, site_metric, wm_sync, site_baseline_item, site_baseline, "
    "brief, app_user, "
    "support_session, service_activation, service_package_event, site_speed_run, client"
)


GUARD_ROW = ("INSERT INTO publisher_guard (id, db_identity, hold_reason, alert_pending, release_note, updated_at) "
             "SELECT 1, %s, '', false, '', now()" % IDENTITY_SQL)


def pytest_configure(config):
    config.addinivalue_line("markers", "real_mfa: тест проверяет настоящую проверку кода TOTP админа (Issue #64)")
    _worker_database(config)
    report = os.getenv("ECHO_TEST_SHARD_REPORT")
    if report and not hasattr(config, "workerinput"):
        config.pluginmanager.register(ShardTimings(report), "echo-shard-timings")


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


def pytest_collection_modifyitems(config, items):
    """Часть набора для одной машины CI (ECHO_TEST_SHARD=k/n, .github/workflows/ci.yml, задание backend-part).
    Без переменной ничего не меняется. Итог части пишет pytest_collection_finish в ECHO_TEST_SHARD_REPORT: итоговое
    задание backend сверяет, что части вместе покрыли весь набор (scripts/check_test_shards.py)."""
    spec = os.getenv("ECHO_TEST_SHARD")
    if not spec:
        return
    k, n = _shard_spec(spec)
    counts = {}
    for item in items:
        counts[_file_of(item)] = counts.get(_file_of(item), 0) + 1
    owner = shard_files(counts, n)
    keep = [it for it in items if owner[_file_of(it)] == k]
    drop = [it for it in items if owner[_file_of(it)] != k]
    if not keep:
        raise pytest.UsageError("ECHO_TEST_SHARD=%s: части не досталось тестов (всего %d)" % (spec, len(items)))
    import hashlib
    import json

    # Одинаковое число тестов еще не гарантирует одинаковый набор на всех машинах.
    ids = sorted(it.nodeid for it in items)
    if len(set(ids)) != len(ids):
        raise pytest.UsageError("Повторяющиеся идентификаторы тестов")
    digest = hashlib.sha256(json.dumps(ids, separators=(",", ":")).encode()).hexdigest()
    config._echo_shard = (k, n, len(items), digest)
    config.hook.pytest_deselected(items=drop)
    items[:] = keep


def pytest_collection_finish(session):
    """Отчет части пишется по окончательному списку тестов (после всех хуков отбора), а не по раскладке: если что-то
    еще отберет тесты, сумма частей не сойдется с total, и итог backend будет красным."""
    shard = getattr(session.config, "_echo_shard", None)
    report = os.getenv("ECHO_TEST_SHARD_REPORT")
    if not shard or not report or getattr(session.config, "workerinput", {}).get("workerid", "gw0") != "gw0":
        return
    import json

    k, n, total, digest = shard
    files = {}
    for item in session.items:
        files[_file_of(item)] = files.get(_file_of(item), 0) + 1
    with open(report, "w", encoding="utf-8") as fh:
        data = {
            "shard": k, "of": n, "total": total, "collection_sha256": digest,
            "nodeids": sorted(item.nodeid for item in session.items), "files": dict(sorted(files.items())),
        }
        json.dump(data, fh, ensure_ascii=False)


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
def alert_channel_file(monkeypatch, tmp_path):
    """Запасной канал оповещений (Issue #628) в тестах во временном каталоге: настоящий файл не трогаем."""
    monkeypatch.setenv("ECHO_ALERT_CHANNEL", str(tmp_path / "alert-channel.env"))


@pytest.fixture(autouse=True)
def new_projects(monkeypatch):
    """Проекты в тестах новые: автоматическое принятие статей включено у них по умолчанию (решение 1277). Иначе итог
    зависел бы от даты запуска. Прежних клиентов проверяет test_service_earlier.py, он возвращает настоящую дату."""
    from datetime import UTC, datetime

    from echo_api import service_activation

    monkeypatch.setattr(service_activation, "NEW_SINCE", datetime(2020, 1, 1, tzinfo=UTC))


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("OAUTH_STATE_KEY", "k" * 40)
    monkeypatch.setenv("YANDEX_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("YANDEX_CLIENT_SECRET", "test-secret-value")
    monkeypatch.setenv("ECHO_COOKIE_SECURE", "0")  # TestClient ходит по http
    monkeypatch.setenv("ECHO_SIGNUP", "open")  # по умолчанию в коде регистрация закрыта
    monkeypatch.setenv("TOKEN_ENC_KEY", "A" * 43)  # 32 нулевых байта в base64url: только для тестов
    monkeypatch.setenv("ECHO_SITE_AUTO_PLAN", "off")  # автозапуск диагностики (Issue #439) включают только его тесты
    monkeypatch.setenv("ECHO_SITE_SETUP_SWEEP", "off")  # обход настройки сайтов (Issue #1207): тесты зовут его сами
    from echo_api import blog_sweep

    monkeypatch.setattr(blog_sweep, "start_sweeper", lambda *a, **k: False)  # Issue #499: тесты зовут sweep_once сами
    monkeypatch.setenv("ECHO_FIRST_COLLECT", "off")  # первый сбор после подключения включают только его тесты
    monkeypatch.setenv("ECHO_WM_QUERIES", "0")  # запросы Вебмастера (в коде on, решение 958): только их тесты
    monkeypatch.setenv("ECHO_WM_DETAILS", "off")  # подробности Вебмастера (в коде on, Issue #973): только их тесты
    monkeypatch.setenv("ECHO_FRESH_NUMBERS", "off")  # оперативные числа (фон, первый сбор): только их тесты
    monkeypatch.delenv("ECHO_SIGNUP_ALLOWLIST", raising=False)
    monkeypatch.delenv("ECHO_CONSENT_VERSION", raising=False)


# Финансовая схема очищается вместе с public. В alembic_version остаются сведения о миграциях.
FINANCE_TABLES = (
    "finance.organization_link, finance.organization, finance.site_cost, finance.lead_credit, "
    "finance.client_payment, finance.fin_balance_check, finance.fin_transaction, finance.fin_import, "
    "finance.fin_counterparty_rule, finance.fin_category, finance.fin_account"
)
CLEAN_TABLES = tuple(name.strip() for name in (TABLES + ", " + FINANCE_TABLES).split(","))


def _cleanup_sql(tables):
    """Имена берутся только из констант тестового набора. Один запрос очищает все таблицы."""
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
    return TestClient(app, follow_redirects=False)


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

