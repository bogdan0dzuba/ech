"""Сводка чисел клиентов без входа (Issue #553, echo_api.numbers_summary): только чтение, без значений и имен.
Яндекс и Google не вызываются: числа записываются как сборщик, синтетическими значениями."""
import re
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, event, func, select, text, update
from sqlalchemy.exc import DBAPIError

from echo_api import brief, connections, crypto, numbers_summary
from echo_api import google_oauth as go
from echo_api import site_baseline as sb
from echo_api import site_health as sh
from echo_api import traffic_sources as ts
from echo_api import yandex_oauth as y
from echo_api.models import (
    AppUser,
    AuditLog,
    Client,
    Connection,
    GoogleSite,
    Membership,
    PageCheck,
    PageTrial,
    PageWatch,
    PageWatchDay,
    PageWatchPage,
    SearchProblem,
    Site,
    SiteBaseline,
    SiteBaselineItem,
    SiteMetric,
    SiteMetricHistory,
    Strategy,
    TgChannel,
    WmSnapshot,
    WmSync,
    YandexQaRun,
    now,
)
from echo_api.publishing import crosspost

# значения, которых в выводе быть не должно: метрики, адреса, имена, идентификаторы, коды подтверждения, токены
NAME = "Секретное Имя Клиента"
SECRET_URL = "https://lida-ai.ru"
VISITS, CLICKS, SESSIONS = 7654321, 8765432, 9876543
COUNTER, PROPERTY = 91827364, "555123987"
HOST = "https:lida-ai.ru:443"
GSC = "sc-domain:lida-ai.ru"
TOKEN_A, TOKEN_R = "y0_ACCESS_secretvalue", "1:REFRESH_secretvalue"
FORBIDDEN = (NAME, "lida-ai.ru", str(VISITS), str(CLICKS), str(SESSIONS), str(COUNTER), PROPERTY, TOKEN_A, TOKEN_R,
             "sc-domain", "wm-uin-secret")


def new_client(db, name=NAME, created=None):
    client = Client(name=name, slug="c-" + uuid.uuid4().hex[:8])
    if created:
        client.created_at = created
    db.add(client)
    db.commit()
    return client


def add_site(db, client, **over):
    values = {"client_id": client.id, "url": SECRET_URL, "engine": "wordpress", "metrika_counter_id": COUNTER,
              "webmaster_host_id": HOST, "gsc_site_url": GSC, "ga4_property_id": PROPERTY, "wm_uin": "wm-uin-secret"}
    values.update(over)
    site = Site(**values)
    db.add(site)
    db.commit()
    return site


def yandex_conn(db, client):
    tokens = y.Tokens(TOKEN_A, TOKEN_R, 4102444800, " ".join(y.SCOPES))
    conn = connections.save_tokens(db, client.id, None, "uid-secret-login", tokens)
    conn.checked_at, conn.check_result = now(), "ok"
    db.commit()
    return conn


def google_conn(db, client, scopes=(go.GSC_SCOPE, go.GA4_SCOPE)):
    row = Connection(client_id=client.id, provider=connections.GOOGLE, provider_uid="", scopes=" ".join(scopes),
                     status="active", access_token_enc=crypto.encrypt(TOKEN_A, client.id, connections.GOOGLE, "access"),
                     refresh_token_enc=crypto.encrypt(TOKEN_R, client.id, connections.GOOGLE, "refresh"),
                     checked_at=now(), check_result="ok")
    db.add(row)
    db.commit()
    return row


def record(db, client, source, data, **kw):
    site = db.scalar(select(Site).where(Site.client_id == client.id))
    got = kw.pop("fetched_at", None) or now()
    if sh.SOURCES[source].get("period"):
        kw.setdefault("period_from", got - timedelta(days=31))
        kw.setdefault("period_to", got - timedelta(days=1))
    assert sh.record(db, client.id, source, sh.subject_of(source, site), data, fetched_at=got, **kw)


def full_lida(db, goals_at=None, **site_over):
    """Клиент как внутренний: сайт, оба подключения, числа всех четырех источников."""
    client = new_client(db)
    add_site(db, client, wm_state="VERIFIED", wm_checked_at=now(), **site_over)
    yandex_conn(db, client)
    google_conn(db, client)
    record(db, client, "goals", {"visits": VISITS, "visits_no_robots": VISITS - 3}, fetched_at=goals_at)
    record(db, client, "indexing", {"articles_published": 3, "articles_in_search": 2, "articles_not_in_search_14d": 0,
                                    "pages_in_search": 12})
    record(db, client, "search", {"impressions": 99_000_000, "clicks": CLICKS, "avg_position": 11.5})
    record(db, client, "diagnostics", {"problems_fatal": 0, "problems_critical": 1, "problems_possible": 2,
                                       "problems_recommendation": 3})
    record(db, client, "google_search", {"impressions": 500, "clicks": 5, "avg_position": 9.0})
    record(db, client, "google_traffic", {"sessions": SESSIONS, "users": 4})
    return client


def summary(db):
    return "\n".join(numbers_summary.run())


def lines_of(text_, prefix):
    return [ln for ln in text_.splitlines() if ln.lstrip().startswith(prefix)]


def test_no_clients_prints_only_header(db):
    out = summary(db)
    assert out.splitlines()[0].startswith("numbers: schema=1 generated=") and "clients=0" in out.splitlines()[0]


def test_client_without_site_is_no_data_not_zero(db):
    new_client(db)
    out = summary(db)
    assert "client 1 internal=no" in out and "site=no" in out
    for group, key in (("metrika", "goals"), ("webmaster", "indexing"), ("gsc", "google_search"),
                       ("ga4", "google_traffic")):
        line = lines_of(out, "%s/%s:" % (group, key))[0]
        assert "status=no_data reason=site_missing" in line and ("values=0/0" in line or "values=-" in line)
        assert "attempt=-" in line and "data=-" in line  # нет данных: не ноль и не выдуманная дата
    assert "connection yandex: status=none" in out and "connection google: status=none" in out


def test_full_client_shows_every_source_with_dates_and_counts(db):
    full_lida(db)
    out = summary(db)
    assert "client 1 internal=lida" in out  # внутренний клиент опознан по сайту, имя и адрес наружу не идут
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    for group, key, values in (("metrika", "goals", "2/3"), ("webmaster", "indexing", "4/4"),
                               ("webmaster", "search", "3/3"), ("webmaster", "diagnostics", "4/4")):
        line = lines_of(out, "%s/%s:" % (group, key))[0]
        assert "status=ok" in line, line
        assert "values=%s" % values in line and "data=%s" % today in line and "result=ok" in line, line
        assert "attempt=%sT" % today in line, line
    # Google печатается не шире, чем видит поддержка (решение 110, п. 4): без счета показателей, даты и периода данных
    for group, key in (("gsc", "google_search"), ("ga4", "google_traffic")):
        line = lines_of(out, "%s/%s:" % (group, key))[0]
        assert "status=no_data reason=support_hidden values=- data=- period=- attempt=%sT" % today in line, line
        assert "result=done" in line, line
    assert "robots=differ leads=not_chosen" in lines_of(out, "metrika/goals:")[0]  # только признаки, без значений
    assert "period=" in lines_of(out, "metrika/goals:")[0] and ".." in lines_of(out, "metrika/goals:")[0]
    assert "connection yandex: status=active reason=- check=ok checked=%s" % today in out
    assert "connection google: status=active reason=- check=ok" in out and "scope_gsc=yes scope_ga4=yes" in out
    assert "selected: counter=yes webmaster=yes gsc=yes ga4=yes wm_state=VERIFIED" in out
    assert "metrika: ok=1" in out and "webmaster: ok=1" in out and "ga4: no_data=1" in out  # итоги по группам


def test_output_has_no_values_names_addresses_or_tokens(db):
    full_lida(db)
    out = summary(db)
    for secret in FORBIDDEN:
        assert secret not in out, secret
    assert "Traceback" not in out and "postgresql" not in out
    # тот же набор знаков пропускает ops/echo-ctl перед печатью в канал SSH (журнал Actions публичный)
    assert all(re.fullmatch(r"[A-Za-z0-9 _=:.,()/+-]{0,300}", ln) for ln in out.splitlines()), out
    assert "://" not in out and "@" not in out


def test_internal_label_only_from_fixed_list_and_www_is_ignored(db):
    a = new_client(db, created=now() - timedelta(days=3))
    add_site(db, a, url="https://www.echo-ai.tech/")
    b = new_client(db, created=now() - timedelta(days=2))
    add_site(db, b, url="https://lida-ai.ru.evil.example")
    c = new_client(db, created=now() - timedelta(days=1))
    add_site(db, c, url="https://other-site.ru")
    out = summary(db)
    assert "client 1 internal=echo-ai" in out and "client 2 internal=no" in out and "client 3 internal=no" in out
    assert "evil" not in out and "other-site" not in out


def test_clients_numbered_by_creation_and_isolated(db):
    first = full_lida(db)
    # имя раньше по алфавиту: номер идет по дате создания, не по имени
    second = new_client(db, name="A", created=now() + timedelta(seconds=5))
    add_site(db, second, url="https://example.ru", metrika_counter_id=1, webmaster_host_id=None, gsc_site_url=None,
             ga4_property_id=None)
    out = summary(db)
    c1 = out.split("client 2 ")[0]
    c2 = out.split("client 2 ")[1]
    assert "client 1 internal=lida" in c1 and "status=ok" in lines_of(c1, "metrika/goals:")[0]
    # у второго клиента числа первого не показываются
    assert "status=not_connected" in lines_of(c2, "metrika/goals:")[0]
    assert "counter=yes webmaster=no gsc=no ga4=no" in c2
    assert first.id != second.id


def test_stale_and_failed_collection_are_visible(db):
    old = now() - timedelta(days=10)
    client = full_lida(db, goals_at=old)
    sh.record_error(db, client.id, "indexing", sh.subject_of("indexing", db.scalar(select(Site))), "rate_limited")
    out = summary(db)
    goals = lines_of(out, "metrika/goals:")[0]
    assert "status=stale" in goals and "data=%s" % old.strftime("%Y-%m-%d") in goals
    idx = lines_of(out, "webmaster/indexing:")[0]
    assert "status=error reason=rate_limited" in idx and "result=rate_limited" in idx, idx
    assert "values=4/4" in idx  # прежние числа остались со своей датой, но сбой виден
    assert VISITS and str(VISITS) not in out


def test_foreign_error_text_never_reaches_output(db):
    client = full_lida(db)
    db.execute(update(SiteMetric).where(SiteMetric.client_id == client.id, SiteMetric.source == "goals")
               .values(status="error", error="token_y0_leak"))
    db.execute(update(Connection).where(Connection.client_id == client.id, Connection.provider == "yandex")
               .values(check_result="secret_leak_abc"))
    db.commit()
    out = summary(db)
    assert "token_y0_leak" not in out and "secret_leak_abc" not in out and "y0_leak" not in out
    assert "result=other" in lines_of(out, "metrika/goals:")[0]  # чужой код превращается в other, не в текст
    assert "check=other" in out


def test_google_without_scope_or_selection_is_no_data_with_reason(db):
    client = new_client(db)
    add_site(db, client, gsc_site_url=None, ga4_property_id=None)
    yandex_conn(db, client)
    google_conn(db, client, scopes=(go.GSC_SCOPE,))
    out = summary(db)
    assert "reason=gsc_not_selected" in lines_of(out, "gsc/google_search:")[0]
    assert "reason=google_scope_not_granted" in lines_of(out, "ga4/google_traffic:")[0]
    assert "scope_gsc=yes scope_ga4=no" in out


def test_needs_action_connection_has_reason_code(db):
    client = full_lida(db)
    db.execute(update(Connection).where(Connection.client_id == client.id, Connection.provider == "yandex")
               .values(status="needs_action", reason="refresh_rejected"))
    db.commit()
    out = summary(db)
    assert "connection yandex: status=needs_action reason=refresh_rejected" in out
    assert "status=action_required reason=refresh_rejected" in lines_of(out, "metrika/goals:")[0]


def test_sitemap_row_shows_dates_and_codes_only(db):
    client = full_lida(db)
    db.add(WmSync(client_id=client.id, host_id=HOST, sitemap_url="https://lida-ai.ru/sitemap.xml",
                  sitemap_hash="a" * 64, sitemap_urls=77, read_status="ok", read_at=now(), submit_status="ok",
                  submit_hash="a" * 64, submitted_at=now(), attempted_at=now()))
    db.commit()
    out = summary(db)
    line = lines_of(out, "webmaster/sitemap:")[0]
    assert "status=ok" in line and "read=ok" in line and "result=ok" in line and "attempt=" in line
    assert "sitemap.xml" not in out and "77" not in line.split("attempt=")[0].replace("values=", "")


def test_one_broken_client_does_not_hide_the_others(db, monkeypatch):
    full_lida(db)
    second = new_client(db, created=now() + timedelta(seconds=5))
    real = numbers_summary.client_view

    def view(db_, number, client):
        if client.id == second.id:
            raise RuntimeError("текст с секретом TOPSECRET")
        return real(db_, number, client)

    monkeypatch.setattr(numbers_summary, "client_view", view)
    out = summary(db)
    assert "client 1 internal=lida" in out
    assert "client 2: summary failed (runtimeerror)" in out and "TOPSECRET" not in out


def test_session_is_pinned_to_one_read_only_connection_and_pool_stays_clean(db, monkeypatch):
    """Б3 приемки: READ ONLY стоит на том же соединении, на котором идет чтение (commit и rollback сессии его не
    меняют), и ни одно соединение пула не возвращается закрытым для записи."""
    from echo_api.database import database_url

    full_lida(db)
    engine = create_engine(database_url(), pool_size=5)
    warm = [engine.connect() for _ in range(3)]  # в пуле несколько соединений: прежний код брал после commit другое
    for c in warm:
        c.close()
    seen = {"pids": set(), "ro": []}
    real = numbers_summary.collect

    def probe(session):
        def look():
            row = session.execute(text(
                "SELECT pg_backend_pid(), current_setting('default_transaction_read_only')")).one()
            seen["pids"].add(row[0])
            seen["ro"].append(row[1])
        look()
        with pytest.raises(DBAPIError):  # запись внутри сводки невозможна
            session.execute(update(Client).values(name="x"))
        session.rollback()
        look()
        session.commit()
        look()
        views = real(session)  # build() внутри откатывает сессию сам
        look()
        return views

    monkeypatch.setattr(numbers_summary, "collect", probe)
    try:
        out = "\n".join(numbers_summary.run(engine))
        assert "client 1 internal=lida" in out
        assert len(seen["pids"]) == 1 and set(seen["ro"]) == {"on"}, seen
        # после сводки ни у одного соединения пула нет READ ONLY
        conns = [engine.connect() for _ in range(5)]
        try:
            states = {c.execute(text("SHOW default_transaction_read_only")).scalar() for c in conns}
        finally:
            for c in conns:
                c.close()
        assert states == {"off"}, states
    finally:
        engine.dispose()
    assert db.scalar(select(Client.name)) == NAME  # данные не изменились


def test_final_day_of_yandex_is_named_without_numbers(db, monkeypatch):
    """Порог окончательности дня Яндекса и замер (Issue #2069): возрасты и число дней, без показов и кликов."""
    line, = lines_of(summary(db), "yandex final day:")
    assert line == ("yandex final day: qa_threshold_unset=0 days=8 basis=assumed runs=0/7 revised_runs=0 "
                    "revised_days=0 oldest=- sites=0 confirmed=- sites_unset=0")
    client = new_client(db)
    for i in range(7):
        db.add(YandexQaRun(client_id=client.id, read_day=now().date() - timedelta(days=i), checked_days=9,
                           revised_days=2 if i == 3 else 0, revised_age=5 if i == 3 else None))
    db.commit()
    line, = lines_of(summary(db), "yandex final day:")
    assert ("days=6 basis=measured runs=7/7 revised_runs=1 revised_days=2 oldest=5 sites=1 confirmed=- sites_unset=0"
            in line) and len(line) <= 300
    monkeypatch.setattr(numbers_summary.article_results, "FINAL_DAYS", 14)
    assert "qa_threshold_unset=1 days=- basis=manual" in summary(db)

    def broken(_db):
        raise RuntimeError("секрет")
    monkeypatch.setattr(numbers_summary.article_results, "measured_final", broken)
    out = summary(db)
    assert "yandex final day: failed (runtimeerror)" in out and "client 1 internal=" in out and "секрет" not in out


def test_main_prints_summary_and_rejects_arguments(db, monkeypatch, capsys):
    full_lida(db)
    assert numbers_summary.main([]) == 0
    out = capsys.readouterr().out
    assert out.startswith("numbers: schema=1") and "client 1 internal=lida" in out
    for secret in FORBIDDEN:
        assert secret not in out
    assert numbers_summary.main(["--all"]) == 2


def test_summary_does_not_change_the_database(db):
    full_lida(db)
    before = db.execute(text("SELECT (SELECT count(*) FROM site_metric), (SELECT max(attempted_at) FROM site_metric), "
                             "(SELECT count(*) FROM connection), (SELECT max(updated_at) FROM connection)")).one()
    db.commit()
    summary(db)
    after = db.execute(text("SELECT (SELECT count(*) FROM site_metric), (SELECT max(attempted_at) FROM site_metric), "
                            "(SELECT count(*) FROM connection), (SELECT max(updated_at) FROM connection)")).one()
    assert tuple(before) == tuple(after)


# --- правки после приемки «сломай» (PR 555, e362648) ---

def test_google_numbers_period_date_and_no_rows_are_not_in_public_output(db):
    """Б1: данные Google в публичном журнале не шире, чем видит поддержка (решение 110, п. 4)."""
    client = full_lida(db)
    out = summary(db)
    for key in ("google_search", "google_traffic"):
        line = lines_of(out, "%s/%s:" % ("gsc" if key == "google_search" else "ga4", key))[0]
        assert "values=-" in line and "data=-" in line and "period=-" in line, line
        assert "/4" not in line and "/2" not in line
    # Google ответил без строк: ни google_no_rows, ни no_rows наружу
    sh.record_error(db, client.id, "google_search", sh.subject_of("google_search", db.scalar(select(Site))), "no_rows")
    out = summary(db)
    line = lines_of(out, "gsc/google_search:")[0]
    assert "no_rows" not in out and "google_no_rows" not in out, line
    assert "result=done" in line, line


def test_google_failure_code_and_non_numeric_states_stay_visible(db):
    client = full_lida(db)
    sh.record_error(db, client.id, "google_traffic", sh.subject_of("google_traffic", db.scalar(select(Site))),
                    "rate_limited")
    out = summary(db)
    assert "result=rate_limited" in lines_of(out, "ga4/google_traffic:")[0]  # сбой нашей стороны это не данные Google
    db.execute(update(Connection).where(Connection.client_id == client.id, Connection.provider == "google")
               .values(status="needs_action", reason="refresh_rejected"))
    db.commit()
    out = summary(db)
    assert "status=action_required reason=google_refresh_rejected" in lines_of(out, "gsc/google_search:")[0]


def test_two_clients_with_the_same_internal_site_are_marked_dup(db):
    """Ж2: сайт по клиентам не уникален, владение не подтверждено: метка не должна указывать на чужого клиента."""
    a = new_client(db, created=now() - timedelta(days=2))
    add_site(db, a)
    b = new_client(db, created=now() - timedelta(days=1))
    add_site(db, b, url="https://www.lida-ai.ru/")
    out = summary(db)
    assert "client 1 internal=dup" in out and "client 2 internal=dup" in out and "internal=lida" not in out


def test_attempt_time_comes_from_attempted_at_not_fetched_at(db):
    """Ж1: главное поле для проверки #454: когда сборщик ходил (attempted_at), а не дата данных (fetched_at)."""
    client = full_lida(db)
    moment = datetime(2026, 12, 14, 3, 39, tzinfo=UTC)
    db.execute(update(SiteMetric).where(SiteMetric.client_id == client.id, SiteMetric.source == "goals")
               .values(attempted_at=moment))
    db.commit()
    assert "attempt=2026-12-14T03:39Z" in lines_of(summary(db), "metrika/goals:")[0]


def test_selected_flags_are_not_swapped_and_group_total_uses_first_source(db):
    client = new_client(db)
    add_site(db, client, gsc_site_url=None, webmaster_host_id=None)
    yandex_conn(db, client)
    google_conn(db, client)
    out = summary(db)
    assert "selected: counter=yes webmaster=no gsc=no ga4=yes" in out
    # у группы «Вебмастер» итог по первому источнику (indexing: нет сайта Вебмастера), а не по последнему (sitemap)
    assert "  webmaster: no_data=1" in out and "ga4: no_data=1" in out


def test_sitemap_status_codes_are_closed_lists_not_free_text(db):
    client = full_lida(db)
    db.add(WmSync(client_id=client.id, host_id=HOST, read_status="secrettext",
                  submit_status="secretother", attempted_at=now()))
    db.commit()
    out = summary(db)
    assert "secret" not in out and "read=other" in out and "result=other" in out


def test_database_error_of_one_client_does_not_break_the_next(db, monkeypatch):
    """Ж1: после сбоя базы у одного клиента сессия откатывается, следующий клиент собирается."""
    full_lida(db)
    second = new_client(db, created=now() + timedelta(seconds=5))
    real = numbers_summary.client_view

    def view(db_, number, client):
        if number == 1:
            db_.execute(text("SELECT * FROM table_that_does_not_exist"))  # транзакция в ошибке
        return real(db_, number, client)

    monkeypatch.setattr(numbers_summary, "client_view", view)
    out = summary(db)
    assert "client 1: summary failed (programmingerror)" in out
    assert "client 2 internal=no" in out and second.id


def test_days_lines_show_period_codes_and_missing_days_without_values(db):
    """Решение 805: строки days дают итог периодов «Аналитики» и число несобранных дней; Google как у поддержки."""
    from echo_api import metric_days as md

    client = full_lida(db)
    end = md._today() - timedelta(days=3)
    days = {end - timedelta(days=i): {"visits": 5, "visits_no_robots": 4} for i in range(60)}
    md.remember_days(db, client.id, "goals", str(COUNTER), days, "backfilled", now())
    md.remember_days(db, client.id, "goals", str(COUNTER), {end - timedelta(days=i): None for i in range(60, 90)},
                     "backfilled", now())
    gdays = {end - timedelta(days=i): {"impressions": 3, "clicks": 1} for i in range(28)}
    md.remember_days(db, client.id, "google_search", GSC, gdays, "backfilled", now())
    db.commit()
    out = summary(db)
    goals = lines_of(out, "days goals:")[0]
    since = (end - timedelta(days=59)).strftime("%Y-%m-%d")
    assert goals == ("  days goals: p28=ok/- p90=no_data/history_short missing90=0 empty90=30 since=%s chart90=60/90"
                     % since), goals
    google = lines_of(out, "days google_search:")[0]
    assert google.startswith("  days google_search: p28=no_data/support_hidden p90=no_data/"), google
    assert "empty90" not in google and "since" not in google and "chart90" not in google
    search = lines_of(out, "days search:")[0]
    assert "p28=no_data/days_not_collected_yet" in search, search  # Вебмастер собирает, дней еще нет
    for secret in FORBIDDEN:
        assert secret not in out, secret
    assert all(re.fullmatch(r"[A-Za-z0-9 _=:.,()/+-]{0,300}", ln) for ln in out.splitlines()), out


def test_day_period_reason_is_the_collection_refusal_not_never_collected(db):
    """Карточка «Поиск Яндекса» у Лиды: Вебмастер подключен, Яндекс отказал в чтении (403). Причина периода это отказ,
    а не «сбор не подключен»."""
    from echo_api import metric_days as md

    client = new_client(db)
    add_site(db, client, wm_state="VERIFIED", wm_checked_at=now())
    yandex_conn(db, client)
    sh.record_error(db, client.id, "search", sh.subject_of("search", db.scalar(select(Site))), "forbidden")
    db.commit()
    got = md.periods(db, client.id, "search", "90")
    assert (got["status"], got["reason"]) == ("error", "forbidden")
    got = md.periods(db, client.id, "goals", "90")  # Метрику еще не собирали вовсе
    assert (got["status"], got["reason"]) == ("no_data", "not_collected_yet")


def test_publish_line_shows_engine_place_state_and_repo_codes_only(db):
    """Строка publish: движок и ответ «где выходят статьи» из закрытых списков, состояние как у клиента, адресов нет."""
    a = new_client(db, created=now() - timedelta(days=3))
    add_site(db, a, url="https://echo-ai.tech/", engine="unknown", blog_place="path", blog_url="https://echo-ai.tech/blog/")
    new_client(db, created=now() - timedelta(days=2))  # сайта нет
    c = new_client(db, created=now() - timedelta(days=1))
    add_site(db, c, url="https://static.example/", engine="static")
    out = summary(db)
    pubs = lines_of(out, "publish:")
    assert pubs[0].strip() == ("publish: engine=unknown place=path state=manual kind=blog reason=manual_section fix=- "
                               "handoff=- repo=- format=-")
    assert pubs[1].strip() == "publish: engine=- place=- state=- kind=- reason=- fix=- handoff=- repo=- format=-"
    assert pubs[2].strip() == ("publish: engine=static place=- state=action_required kind=repo reason=no_access "
                               "fix=no_access handoff=- repo=- format=-")
    assert "echo-ai.tech/blog" not in out and "static.example" not in out
    assert all(re.fullmatch(r"[A-Za-z0-9 _=:.,()/+-]{0,300}", ln) for ln in out.splitlines()), out


def test_channels_line_tells_whether_announcements_and_merges_go_by_themselves(db):
    a = new_client(db, created=now() - timedelta(days=3))
    add_site(db, a, url="https://one.example/", engine="static")
    db.add(TgChannel(client_id=a.id, status="active", chat_id="-1001", chat_title="Канал", chat_username="secret_name",
                     created_at=now(), updated_at=now()))
    db.commit()
    assert lines_of(summary(db), "channels:")[0].strip() == "channels: tg=active/off vk=- threads=- merge=-"
    crosspost.grant(db, a.id, "tg", "-1001", user_id=None, now=now())
    db.commit()
    out = summary(db)
    assert lines_of(out, "channels:")[0].strip() == "channels: tg=active/on vk=- threads=- merge=-"
    assert "secret_name" not in out and "-1001" not in out


def test_days_line_names_metrika_without_visits_not_other(db):
    """Решение 876: окно Метрики без визитов печатается своей причиной (по ней проверяют выкат), а не other."""
    client = full_lida(db)
    db.execute(text("DELETE FROM site_metric WHERE client_id = :c AND source = 'goals'"), {"c": client.id})
    db.commit()
    sh.record_error(db, client.id, "goals", str(COUNTER), "no_rows", started_at=now())
    db.commit()
    out = summary(db)
    goals = lines_of(out, "days goals:")[0]
    assert "p28=no_data/metrika_no_visits p90=no_data/metrika_no_visits" in goals, goals
    assert "reason=metrika_no_visits" in lines_of(out, "metrika/goals:")[0]


def test_members_line_counts_login_kinds_without_names_or_addresses(db):
    """Строка members различает клиентов по способу входа (Issue #899); адресов и имен в выводе нет."""
    a = new_client(db, created=now() - timedelta(days=2))
    b = new_client(db, created=now() - timedelta(days=1))
    mail = AppUser(email="walkthrough-owner@example.test", display_name="Проверка", platform_role="client")
    ya = AppUser(yandex_uid="777", yandex_login="ya-owner-login", display_name="Яндекс", platform_role="admin")
    db.add_all([mail, ya])
    db.flush()
    db.add_all([Membership(user_id=ya.id, client_id=a.id, role="owner"),
                Membership(user_id=mail.id, client_id=b.id, role="owner")])
    db.commit()
    out = summary(db)
    assert [ln.strip() for ln in lines_of(out, "members:")] == [
        "members: total=1 owners=1 email=0 yandex=1 staff=1", "members: total=1 owners=1 email=1 yandex=0 staff=0"]
    assert "walkthrough" not in out and "ya-owner-login" not in out and "Проверка" not in out


def test_speed_line_shows_status_counts_and_failure_code_without_values(db):
    """Скорость сайта (Issue #38, решение 1016): строка pagespeed/speed со статусом, числом показателей, датой и итогом
    попытки, как у других источников; значений оценок и LCP нет, нет замера это no_data, а сбой виден кодом."""
    client = full_lida(db)
    out = summary(db)
    line = lines_of(out, "pagespeed/speed:")[0]
    assert "status=no_data" in line and "attempt=-" in line and "data=-" in line, line  # замера не было: не ноль
    record(db, client, "speed", {"perf_mobile": 87, "perf_desktop": 99, "lcp_ms": 2345, "cls": 0.012})
    out = summary(db)
    line = lines_of(out, "pagespeed/speed:")[0]
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    assert "status=ok" in line and "values=4/4" in line and "data=%s" % today in line and "result=ok" in line, line
    assert "87" not in line and "2345" not in line and "0.012" not in line, line
    assert "pagespeed: ok=1" in out  # итог группы
    site = db.scalar(select(Site).where(Site.client_id == client.id))
    sh.record_error(db, client.id, "speed", sh.subject_of("speed", site), "timeout",
                    started_at=now() + timedelta(seconds=1))
    db.commit()
    line = lines_of(summary(db), "pagespeed/speed:")[0]
    assert "result=timeout" in line and "data=%s" % today in line, line  # прежний замер и его дата остаются


def test_brief_line_tells_never_approved_from_outdated_approval(db):
    """Строка brief (Issue #625): «не подтверждали» и «подтвердили прежний текст» различимы, хеша и текста брифа нет."""
    client = full_lida(db)
    user = AppUser(email="owner-brief@example.invalid", display_name="Проверка")
    db.add(user)
    db.flush()
    line = lines_of(summary(db), "brief:")[0]
    assert line.strip() == "brief: approval=none approved=- saved=- exported=- plan_approved=-", line
    data = {"company": "Компания Секретное", "services": "Услуга", "regions": "Россия"}
    brief.save(db, client.id, user.id, data)
    db.commit()
    line = lines_of(summary(db), "brief:")[0]
    assert "approval=none approved=- saved=20" in line, line
    sha = brief.public_state(db, client.id)["full_sha"]
    brief.approve_public(db, client.id, user.id, sha)
    db.commit()
    line = lines_of(summary(db), "brief:")[0]
    assert "approval=current approved=20" in line, line
    brief.save(db, client.id, user.id, dict(data, services="Другая услуга"))
    db.commit()
    out = summary(db)
    line = lines_of(out, "brief:")[0]
    assert "approval=stale approved=20" in line, line  # время прежнего подтверждения остается видно
    assert sha[:12] not in out and "Секретное" not in out and "Другая" not in out


def test_brief_line_failure_does_not_hide_the_client(db, monkeypatch):
    client = full_lida(db)
    user = AppUser(email="owner-brief@example.invalid", display_name="Проверка")
    db.add(user)
    db.flush()
    brief.save(db, client.id, user.id, {"company": "К", "services": "У", "regions": "Р"})
    brief.approve_public(db, client.id, user.id, brief.public_state(db, client.id)["full_sha"])
    db.commit()

    def broken(*a, **kw):
        raise RuntimeError("секрет в тексте ошибки")

    monkeypatch.setattr(numbers_summary.brief, "public_state", broken)
    out = summary(db)
    assert lines_of(out, "brief:")[0].strip() == "brief: failed (runtimeerror)"
    assert "metrika/goals:" in out and "секрет" not in out


def test_baseline_line_shows_state_only(db, monkeypatch):
    client = full_lida(db)
    user = AppUser(email="admin-baseline@example.invalid", display_name="Проверка", platform_role="super_admin")
    db.add(user)
    db.commit()
    before = lines_of(summary(db), "baseline:")[0].strip()
    sb.create(db, client.id, user, control_reason="no_suitable_page")
    db.commit()
    after = lines_of(summary(db), "baseline:")[0].strip()
    assert (before, after) == ("baseline: state=none", "baseline: state=draft")
    monkeypatch.setattr(numbers_summary.sb, "list_states", lambda *a: 1 / 0)
    out = summary(db)
    assert "baseline: state=failed" in out and "metrika/goals:" in out


def _strategy(db, client, version, *sources):
    site = db.scalar(select(Site).where(Site.client_id == client.id))
    db.add(Strategy(client_id=client.id, site_id=site.id, site_url=site.url, version=version, veto_sha="v", inputs=[],
                    result={"state": [{"key": key, "items": items} for key, items in sources]}, plan_sha="p"))
    db.commit()


def test_google_data_line_counts_leftovers_only_without_live_connection(db):
    """Строка google data (Issue #1508): остатки данных Google считаются у проекта без действующего подключения;
    пустые строки источников и данные Яндекса не в счет, чужой проект не в счет."""
    number = [{"key": "clicks", "value": CLICKS}]
    first, second = new_client(db, created=now() - timedelta(days=2)), new_client(db)
    for client in (first, second):
        add_site(db, client)
    conn = google_conn(db, first)
    _strategy(db, first, 1, ("gsc", number), ("search", number))
    _strategy(db, first, 2, ("ga4", number))
    _strategy(db, first, 3, ("gsc", []), ("ga4", []), ("search", number))
    record(db, first, "google_search", {"impressions": 500, "clicks": 5, "avg_position": 9.0})
    record(db, first, "search", {"impressions": 99, "clicks": 9, "avg_position": 11.5})
    live, empty = lines_of(summary(db), "google data:")
    assert re.fullmatch(r"  google data: via=cabinet since=20\S+Z strategies=- rows=- baseline=0", live), live
    assert empty == "  google data: via=none since=- strategies=0 rows=0 baseline=0"
    conn.delegated_domain = "lida-ai.ru"
    db.commit()
    assert "via=link since=20" in lines_of(summary(db), "google data:")[0]
    conn.status = "revoked"
    db.commit()
    kept = db.scalar(select(func.count()).select_from(SiteMetricHistory).where(
        SiteMetricHistory.client_id == first.id, SiteMetricHistory.source == "google_search"))
    out = summary(db)
    assert lines_of(out, "google data:") == [
        "  google data: via=none since=- strategies=2 rows=%d baseline=0" % (1 + kept), empty]
    assert str(CLICKS) not in out
    connections.revoke(db, first.id, provider=connections.GOOGLE)
    assert lines_of(summary(db), "google data:") == [empty, empty]  # «Отключить Google» стирает все посчитанное


def test_google_data_line_counts_old_baseline_rows_even_when_connected(db):
    client = full_lida(db)
    base = SiteBaseline(client_id=client.id, site_url="https://old.example")
    db.add(base)
    db.flush()
    for origin in ("google_search_console", "google_ga4", "yandex_webmaster"):
        db.add(SiteBaselineItem(baseline_id=base.id, client_id=client.id, source="search", origin=origin,
                                status="unavailable", reason="no_access", subject="x", method="manual",
                                captured_at=now()))
    db.commit()
    assert lines_of(summary(db), "google data:")[0].endswith("strategies=- rows=- baseline=2")


def test_google_data_line_failure_does_not_hide_the_client(db, monkeypatch):
    full_lida(db)
    monkeypatch.setattr(numbers_summary, "BASELINE_GOOGLE", 1)
    out = summary(db)
    assert "google data: failed (" in out and "metrika/goals:" in out


def test_google_data_line_counts_page_watch_and_site_add_leftovers(db):
    """Остаток только в проверке страниц и добавлении сайта: тоже данные Google, erase_google_data их стирает."""
    client = new_client(db)
    site = add_site(db, client)
    db.add(PageWatch(client_id=client.id, hold_new=True))  # один запрет без итогов: не данные Google
    db.commit()

    def rows():
        return lines_of(summary(db), "google data:")[0].split("rows=")[1].split()[0]

    assert rows() == "0"
    leftovers = (
        PageWatchPage(client_id=client.id, url="https://lida-ai.ru/a", impressions=77, clicks=7),
        PageWatchDay(client_id=client.id, day=now().date(), total=1, checked=1, indexed=1, buckets={}),
        SearchProblem(client_id=client.id, engine="google", code="noindex", subject="s", pages=1, first_seen=now(),
                      last_seen=now()),
        PageTrial(client_id=client.id, kind="links", status="running", pages=[], apply_until=now()),
        GoogleSite(site_id=site.id, client_id=client.id, host="lida-ai.ru", conn_version="v", next_at=now(),
                   deadline_at=now()))
    for number, row in enumerate(leftovers, 1):
        db.add(row)
        db.commit()
        assert rows() == str(number), type(row).__name__
    db.get(PageWatch, client.id).indexed = 1
    db.commit()
    assert rows() == "6"
    connections.revoke(db, client.id, provider=connections.GOOGLE)
    assert rows() == "0"


def test_page_watch_line_shows_state_and_reasons_of_own_projects_only(db):
    client = new_client(db)
    add_site(db, client)
    db.execute(update(Site).where(Site.client_id == client.id).values(
        gsc_site_url="sc-domain:lida-ai.ru", webmaster_host_id="https:lida-ai.ru:443"))
    db.execute(update(Client).where(Client.id == client.id).values(internal=True))
    db.commit()

    def line():
        return lines_of(summary(db), "page watch:")[0].strip()

    assert line() == "page watch: state=off run=- status=- why=- google=no yandex=no site=no check=- check_why=-"
    db.add(PageWatch(client_id=client.id, enabled=True, run_at=now(), run_status="partial", run_error="timeout"))
    for engine, code, subject in (("google", "noindex", "sc-domain:lida-ai.ru"),
                                  ("yandex", "removed:LOW_QUALITY", "https:lida-ai.ru:443")):
        db.add(SearchProblem(client_id=client.id, engine=engine, code=code, subject=subject, pages=3, first_seen=now(),
                             last_seen=now()))
    db.commit()
    assert line().startswith("page watch: state=on run=2")
    assert line().endswith("status=partial why=timeout google=yes yandex=removed_low_quality site=no check=- "
                           "check_why=-")
    db.add(PageCheck(client_id=client.id, subject="lida-ai.ru", run_at=now(), run_error="sitemap_not_found", checked=1,
                     bad=[]))
    db.add(SearchProblem(client_id=client.id, engine="site", code="sitemap", subject="lida-ai.ru", first_seen=now(),
                         last_seen=now()))
    db.commit()
    assert " yandex=removed_low_quality site=sitemap check=2" in line()
    assert line().endswith(" check_why=sitemap_not_found")
    db.execute(update(Client).where(Client.id == client.id).values(internal=False))
    db.execute(update(PageWatch).values(enabled=False))
    db.add(AuditLog(client_id=client.id, actor_role="client", action="page_watch.settings",
                    detail={"enabled": False, "hold_new": False, "off": True}))
    db.commit()
    assert "state=by_owner" in line() and " google=- yandex=- site=- check=2" in line()


def yandex_event(path, event, day, why=None, host="echo-ai.tech", http=None):
    return {"url": "https://%s%s" % (host, path), "title": NAME, "event_date": day, "last_access": day, "event": event,
            "excluded_url_status": why, "bad_http_status": http, "target_url": None}


def test_yandex_pages_show_dates_of_the_open_site_only(db, monkeypatch):
    """Адреса страниц печатаются только у нашего публичного сайта."""
    client = new_client(db)
    add_site(db, client, url="https://echo-ai.tech/")
    host = "https:echo-ai.tech:443"

    def setup(internal, url="https://echo-ai.tech/", subject=host):
        db.execute(update(Client).where(Client.id == client.id).values(internal=internal))
        db.execute(update(Site).where(Site.client_id == client.id).values(url=url, webmaster_host_id=subject))
        db.commit()

    def said():
        return [line.strip() for line in lines_of(summary(db), "yandex page")]

    setup(True)
    assert said() == ["yandex pages: read=- truncated=- total=0 removed=0"]
    fresh, copied, dropped, old = (now() - timedelta(days=n) for n in (2, 3, 9, 120))

    def at(moment):  # сводка печатает минуты UTC
        return "at=%s seen=%s" % ((numbers_summary._moment(moment),) * 2)

    db.add(WmSnapshot(client_id=client.id, kind="events", host_id=host, attempted_at=now(),
                      fetched_at=datetime(2026, 12, 29, 3, 30, tzinfo=UTC), status="ok", items={"rows": [
                          yandex_event("/blog/", "APPEARED_IN_SEARCH", fresh.isoformat()),
                          yandex_event("/", "REMOVED_FROM_SEARCH", dropped.isoformat(), "HOST_ERROR"),
                          yandex_event("/", "APPEARED_IN_SEARCH", old.isoformat()),
                          yandex_event("/copy/", "REMOVED_FROM_SEARCH", copied.isoformat(), "NOT_CANONICAL"),
                          yandex_event("/aZ9-Token/?key=1", "REMOVED_FROM_SEARCH", old.isoformat(), "HTTP_ERROR",
                                       http=404)]}))
    db.commit()
    assert said() == [
        "yandex pages: read=2026-12-29T03:30Z truncated=no total=4 removed=1",
        "yandex page: event=removed_from_search why=host_error counted=yes %s http=- path=/" % at(dropped),
        "yandex page: event=appeared_in_search why=- counted=no %s http=- path=/blog/" % at(fresh),
        "yandex page: event=removed_from_search why=not_canonical counted=no %s http=- path=/copy/" % at(copied),
        "yandex page: event=removed_from_search why=http_error counted=no %s http=404 path=other" % at(old)]
    monkeypatch.setattr(numbers_summary, "YANDEX_PAGES", 1)
    assert [line.split(" counted=")[0] for line in said()[1:]] == [
        "yandex page: event=removed_from_search why=host_error"]
    db.execute(update(WmSnapshot).values(items={"rows": [
        yandex_event("/a@b/", "APPEARED_IN_SEARCH", fresh.isoformat()),
        yandex_event("/%D0%B0/" + "я" * 5000, "ODD EVENT", fresh.isoformat(), "Код с пробелом")]}))
    db.commit()
    monkeypatch.setattr(numbers_summary, "YANDEX_PAGES", 60)
    assert sorted(line.split(" at=")[0] + line[-11:] for line in said()[1:]) == [
        "yandex page: event=appeared_in_search why=- counted=no path=other",
        "yandex page: event=other why=other counted=no path=other"]
    db.execute(update(WmSnapshot).values(items={"rows": [
        {**yandex_event("/", "APPEARED_IN_SEARCH", fresh.isoformat()), "last_access": "0001-01-01T00:00:00+03:00"}]}))
    db.commit()
    assert said()[1].endswith(" seen=other http=- path=/")
    db.execute(update(WmSnapshot).values(items={"rows": [{"url": 7, "event_date": fresh.isoformat()}]}))
    db.commit()
    assert re.fullmatch(r"yandex pages: failed \([a-z]+\)", said()[0]) and len(said()) == 1  # остальное цело
    setup(True, subject="https:other.ru:443")  # снимок прежнего сайта Вебмастера не показываем
    assert said() == ["yandex pages: read=- truncated=- total=0 removed=0"]
    setup(False)  # сайт наш, а проект не отмечен внутренним: владение не подтверждено
    assert said() == []
    setup(True, url=SECRET_URL)  # свой проект, но сайт другой
    assert said() == []


def test_google_data_line_reads_every_table_that_disconnect_erases(db):
    """Новая таблица в erase_google_data без счетчика здесь дала бы ложный ноль: перечни сверяются по самим запросам."""
    client = new_client(db)
    add_site(db, client)
    seen = []

    def spy(conn, cursor, statement, *rest):
        seen.append(statement)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", spy)
    try:
        connections.erase_google_data(db, client.id)
        erased = {t for q in seen for t in re.findall(r"^(?:DELETE FROM|UPDATE) (\w+)", q)}
        seen.clear()
        numbers_summary._google_data(db, client.id, None)
        counted = {t for q in seen for t in re.findall(r"FROM (\w+)", q)}
    finally:
        event.remove(engine, "before_cursor_execute", spy)
    # site: выбранный сайт и ресурс видны в selected; версии стратегии erase_google меняет, только если числа есть
    assert {"article_result", "weekly_signal", "page_trial"} <= erased
    assert counted == (erased - {"site"}) | {"strategy", "site_baseline_item"}


def test_google_data_line_hides_counts_while_connection_needs_action(db):
    client = full_lida(db)
    conn = db.scalar(select(Connection).where(Connection.client_id == client.id, Connection.provider == "google"))
    conn.status, conn.reason = "needs_action", "refresh_rejected"
    conn.created_at = datetime(2026, 12, 1, tzinfo=UTC)
    conn.attempt_at = datetime(2026, 12, 20, 9, 30, tzinfo=UTC)
    db.commit()
    assert lines_of(summary(db), "google data:") == [
        "  google data: via=cabinet since=2026-12-20T09:30Z strategies=- rows=- baseline=0"]


def test_longest_codes_keep_goals_line_within_the_server_limit(db):
    """Самые длинные коды сбоя сразу во всех полях строки metrika/goals: она остается целой (Issue #773, Ж2)."""
    code = max(sh.ERROR_CODES, key=len)
    detail = max((ts.pack(c, d) for c in sh.ERROR_CODES for d in ts.DETAILS), key=len)
    assert len(detail) == 32  # предел колонки site_traffic_state.error
    line = numbers_summary._line("metrika", {
        "key": "goals", "status": "needs_action", "reason": code, "values": 99, "total": 99,
        "data": "2026-12-28", "period": "2026-11-29..2026-12-28", "attempt": "2026-12-28T15:43Z",
        "result": code, "robots": "differ", "leads": "not_chosen", "sources": "error:" + detail,
        "unknown": "sources+engines", "ai_ads": "yes"})
    assert numbers_summary._fit(line) == line


def test_any_too_long_line_is_replaced_and_the_rest_stays(db, monkeypatch):
    """Строка длиннее предела ops/echo-ctl в любом разделе не роняет сводку остальных клиентов."""
    full_lida(db)
    real = numbers_summary._line
    monkeypatch.setattr(numbers_summary, "_line", lambda group, s: real(group, s) + (
        " x=" + "a" * 300 if s["key"] == "goals" else ""))
    out = summary(db).splitlines()
    assert "  metrika/goals: too_long" in out and all(len(ln) <= numbers_summary.LINE_MAX for ln in out)
    assert any(ln.startswith("  webmaster/indexing: status=") for ln in out)
