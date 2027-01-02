"""Строка «чего обычно ждать» (Issue #2203): 10, 45, 75 и 120 дней, без статей, с остановленной работой. Обещаний и
слов об отставании клиенту нет; факт важнее срока; нет данных это не ноль."""
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from test_article_results import published
from test_echo_results import TODAY, index_row, view
from test_google_metrics import genv, ggw  # noqa: F401  (фикстуры)
from test_google_metrics import world as gworld

from echo_api import connections as conns
from echo_api import lead_goals, monthly_report, outlook, work_access
from echo_api import weekly_report as wr
from echo_api.models import ArticleDay, ArticleDayPage, Client, DeletionRequest, ServicePackage, Site, now
from echo_api.site_health import MSK

# обещания и слова об отставании: в строке клиента их нет ни при каком сроке
BANNED = ("гарант", "обещ", "точно", "обязательно", "отста", "медлен", "уже пора", "будут")


def metrika_day(db, cid, pid, day, visits=0, leads=0, leads_set=None):
    stamp = datetime(day.year, day.month, day.day, 12, tzinfo=UTC)
    db.add(ArticleDay(client_id=cid, source="metrika", day=day, subject="1", status="ok", attempted_at=stamp,
                      fetched_at=stamp, pages_fp="0" * 64, leads_set=leads_set))
    db.flush()
    if visits or leads:
        db.add(ArticleDayPage(client_id=cid, source="metrika", day=day, publication_id=pid, visits=visits,
                              leads=leads))
    db.commit()


@pytest.mark.parametrize(("days", "words"), [
    (10, "людей из поиска может еще не быть"),
    (45, "начинают показываться"),
    (75, "первые переходы"),
    (120, "могут приходить обращения"),
])
def test_expectation_by_days(web, db, genv, ggw, days, words):  # noqa: F811
    cid = gworld(web, db, ggw)
    published(db, cid, "a", TODAY - timedelta(days=days))
    got = outlook.view(db, cid, TODAY)
    assert got["days"] == days
    assert got["text"].startswith(f"Статьи выходят {days} ") and "статей на сайте: 1." in got["text"]
    assert words in got["text"] and "Обычно" in got["text"]
    assert not any(w in got["text"].lower() for w in BANNED)
    assert got["behind"] is (days > 90)
    assert view(db, cid)["outlook"] == got["text"]  # «Обзор» показывает ту же строку


def test_counted_from_first_article_and_withdrawn_ignored(web, db, genv, ggw):  # noqa: F811
    cid = gworld(web, db, ggw)
    published(db, cid, "gone", TODAY - timedelta(days=200), withdrawn=True)
    published(db, cid, "first", TODAY - timedelta(days=45))
    published(db, cid, "second", TODAY - timedelta(days=2))
    published(db, cid, "later", TODAY + timedelta(days=2))  # после дня отчета: в строку не идет
    got = outlook.view(db, cid, TODAY)
    assert got["days"] == 45 and "статей на сайте: 2." in got["text"]


def test_no_articles(web, db, genv, ggw):  # noqa: F811
    cid = gworld(web, db, ggw)
    got = outlook.view(db, cid, TODAY)
    assert got == {"text": "Статей на сайте пока нет. Сроки считаем с первой вышедшей статьи.", "days": None,
                   "behind": False}


@pytest.mark.parametrize("how", ["publishing_paused_at", "site_off_at"])
def test_stopped_work_gives_no_expectations(web, db, genv, ggw, how):  # noqa: F811
    cid = gworld(web, db, ggw)
    published(db, cid, "a", TODAY - timedelta(days=120))
    setattr(db.get(Client, cid), how, datetime(TODAY.year, TODAY.month, TODAY.day, 8, tzinfo=UTC))
    db.commit()
    got = outlook.view(db, cid, TODAY)
    assert got["text"] == ("Первая статья вышла 120 дней назад, статей на сайте: 1. "
                           "Сейчас работа по сайту остановлена, поэтому сроки не называем.")
    assert got["behind"] is False


def test_people_came_beats_the_calendar(web, db, genv, ggw):  # noqa: F811
    cid = gworld(web, db, ggw)
    pid = published(db, cid, "a", TODAY - timedelta(days=10))
    metrika_day(db, cid, pid, TODAY - timedelta(days=4), visits=7)
    text = outlook.view(db, cid, TODAY)["text"]
    assert "визитов за все время не меньше 7" in text and "еще не быть" not in text


def test_no_numbers_is_not_zero(web, db, genv, ggw):  # noqa: F811
    cid = gworld(web, db, ggw)
    pid = published(db, cid, "a", TODAY - timedelta(days=75))
    assert "Сколько людей пришло из поиска: нет данных." in outlook.view(db, cid, TODAY)["text"]
    metrika_day(db, cid, pid, TODAY - timedelta(days=4))  # числа собраны, визитов не было: про ноль и отставание молчим
    text = outlook.view(db, cid, TODAY)["text"]
    assert "нет данных" not in text and "0 " not in text.split(".", 1)[1]


def test_shown_in_yandex_counts_as_a_fact(web, db, genv, ggw):  # noqa: F811
    cid = gworld(web, db, ggw)
    pid = published(db, cid, "a", TODAY - timedelta(days=120))
    index_row(db, cid, pid, "in_search")
    got = outlook.view(db, cid, TODAY)
    assert "1 статья уже видна в поиске Яндекса." in got["text"] and got["behind"] is False


def test_other_project_numbers_are_not_used(web, db, genv, ggw):  # noqa: F811
    cid = gworld(web, db, ggw)
    pid = published(db, cid, "a", TODAY - timedelta(days=75))
    metrika_day(db, cid, pid, TODAY - timedelta(days=4), visits=5)
    other = Client(name="Чужой", slug="chuzhoy-outlook")
    db.add(other)
    db.commit()
    assert outlook.view(db, other.id, TODAY)["days"] is None


def test_monthly_report_stores_the_line_as_of_month_end(web, db, genv, ggw):  # noqa: F811
    cid = gworld(web, db, ggw)
    month = (TODAY.replace(day=1) - timedelta(days=1)).replace(day=1)
    published(db, cid, "a", month)
    published(db, cid, "next", TODAY)
    ctx_end = monthly_report.last_day(month)
    ctx = wr.Ctx(db, cid, month, TODAY, wr._moment(), False, end=ctx_end,
                 prev_start=monthly_report.pkgs.add_months(month, -1))
    parts = monthly_report.build_parts(ctx)
    days = (ctx_end - month).days
    assert parts["header"]["body"]["outlook"].startswith(f"Статьи выходят {days} ")
    assert "статей на сайте: 1." in parts["header"]["body"]["outlook"]


def test_month_end_line_ignores_later_stop(web, db, genv, ggw):  # noqa: F811
    """Отчет собирают после конца месяца: паузу, поставленную позже, строка на конец месяца не называет."""
    cid = gworld(web, db, ggw)
    published(db, cid, "a", TODAY - timedelta(days=60))
    client = db.get(Client, cid)
    client.publishing_paused_at = datetime(TODAY.year, TODAY.month, TODAY.day, 12, tzinfo=UTC)
    db.commit()
    assert "остановлена" not in outlook.view(db, cid, TODAY - timedelta(days=20))["text"]
    assert "остановлена" in outlook.view(db, cid, TODAY)["text"]


def test_day_zero_reads_well_in_any_report():
    assert outlook.text(0, 1).startswith("Первая статья только что вышла, статей на сайте: 1.")


def today_msk():
    return now().astimezone(MSK).date()


def package(db, cid, **over):
    row = ServicePackage(client_id=cid, plan_title="Тест", articles_per_month=4, term_months=6,
                         start_day=today_msk() - timedelta(days=100), **over)
    db.add(row)
    db.commit()
    return row


@pytest.mark.parametrize("how", ["suspended", "deletion_request", "ended", "setup", "awaiting_payment"])
def test_current_states_without_work_give_no_expectations(web, db, genv, ggw, monkeypatch, how):  # noqa: F811
    cid = gworld(web, db, ggw)
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    published(db, cid, "a", today_msk() - timedelta(days=45))
    client = db.get(Client, cid)
    client.internal = False
    if how == "suspended":
        client.status = "suspended"
    elif how == "deletion_request":
        db.add(DeletionRequest(client_id=cid, client_ref=str(cid), status="new"))
    elif how == "ended":
        package(db, cid, closed_at=now(), closed_reason="ended")
    elif how == "awaiting_payment":
        package(db, cid, kind="paid")  # открытый платный тариф без оплаты за сегодня
    db.commit()
    text = outlook.view(db, cid, today_msk())["text"]
    assert outlook.STOPPED_TEXT in text and "Обычно" not in text


@pytest.mark.parametrize("how", ["ended", "setup", "awaiting_payment"])
def test_observe_mode_payment_states_do_not_stop(web, db, genv, ggw, monkeypatch, how):  # noqa: F811
    """Проверка оплаты только наблюдает: статьи выходят, значит строка не говорит об остановке."""
    monkeypatch.setenv("ECHO_PAID_ACCESS", "observe")
    cid = gworld(web, db, ggw)
    published(db, cid, "a", today_msk() - timedelta(days=45))
    db.get(Client, cid).internal = False
    db.commit()
    if how == "ended":
        package(db, cid, closed_at=now(), closed_reason="ended")
    elif how == "awaiting_payment":
        package(db, cid, kind="paid")
    assert work_access.allows(db, cid, "publish")
    for day in (today_msk(), today_msk() - timedelta(days=1)):
        assert outlook.STOPPED_TEXT not in outlook.view(db, cid, day)["text"]


def test_not_connected_yet_and_no_articles_is_not_stopped(web, db, genv, ggw, monkeypatch):  # noqa: F811
    cid = gworld(web, db, ggw)
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    db.get(Client, cid).internal = False
    db.commit()
    assert outlook.view(db, cid, today_msk())["text"].endswith("Сроки считаем с первой вышедшей статьи.")


def test_month_end_line_knows_the_tariff_had_ended(web, db, genv, ggw, monkeypatch):  # noqa: F811
    cid = gworld(web, db, ggw)
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    db.get(Client, cid).internal = False
    db.commit()
    end = today_msk() - timedelta(days=10)
    published(db, cid, "a", end - timedelta(days=60))
    package(db, cid, closed_at=now() - timedelta(days=30), closed_reason="ended")
    assert outlook.STOPPED_TEXT in outlook.view(db, cid, end)["text"]
    assert outlook.STOPPED_TEXT not in outlook.view(db, cid, end - timedelta(days=40))["text"]  # тогда еще шел
    package(db, cid)  # новый тариф: работа снова идет
    assert outlook.STOPPED_TEXT not in outlook.view(db, cid, end)["text"]


def test_leads_are_named_only_for_the_current_goals(web, db, genv, ggw):  # noqa: F811
    cid = gworld(web, db, ggw)
    pid = published(db, cid, "a", TODAY - timedelta(days=45))
    site = db.scalar(select(Site).where(Site.client_id == cid))
    site.metrika_counter_id = site.lead_goals_counter = "1"
    site.lead_goal_ids = [7]
    db.commit()
    metrika_day(db, cid, pid, TODAY - timedelta(days=4), visits=3, leads=1, leads_set=lead_goals.fingerprint([7]))
    assert "Через статьи уже есть заявки." in outlook.view(db, cid, TODAY)["text"]
    site.lead_goal_ids = [8]  # выбрали другие цели: прежние числа заявок к ним не относятся
    db.commit()
    text = outlook.view(db, cid, TODAY)["text"]
    assert "есть заявки" not in text and "визитов за все время не меньше 3" in text


def test_yandex_index_counts_only_with_working_access(web, db, genv, ggw):  # noqa: F811
    cid = gworld(web, db, ggw)
    pid = published(db, cid, "a", TODAY - timedelta(days=45))
    index_row(db, cid, pid, "in_search")
    assert "в поиске Яндекса" in outlook.view(db, cid, TODAY)["text"]
    conns.get(db, cid).status = "needs_action"
    db.commit()
    assert "в поиске Яндекса" not in outlook.view(db, cid, TODAY)["text"]


def test_service_hold_stops_in_observe_mode_too(web, db, genv, ggw, monkeypatch):  # noqa: F811
    """Остановка обслуживания не про оплату: она действует и пока проверка оплаты только наблюдает."""
    monkeypatch.setenv("ECHO_PAID_ACCESS", "observe")
    cid = gworld(web, db, ggw)
    published(db, cid, "a", today_msk() - timedelta(days=45))
    db.get(Client, cid).status = "suspended"
    db.commit()
    assert outlook.STOPPED_TEXT in outlook.view(db, cid, today_msk())["text"]
