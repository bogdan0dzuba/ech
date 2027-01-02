"""Причины «нет данных» у периода (Issue #818, п. 5): мутации условий history_short и причины Google выживали."""
from datetime import timedelta

from test_google_metrics import connect, genv, ggw  # noqa: F401 - фикстуры подключения Google
from test_metric_days import _gsc_site, client, periods, put, today  # noqa: F401 - client это фикстура

from echo_api.models import SiteMetric, now


def _visits(i):
    return {"visits": 3}


def test_gap_after_first_numbers_is_incomplete_period_not_history_short(web, db, client):  # noqa: F811
    """«Числа есть с такой-то даты» обещает, что дальше пропусков нет: плитка складывает дни с этой даты."""
    end = today() - timedelta(days=3)
    put(db, client, "goals", end - timedelta(days=27), end - timedelta(days=15), lambda i: None)
    put(db, client, "goals", end - timedelta(days=14), end, lambda i: None if i == 9 else _visits(i))
    body = periods(web)
    assert (body["status"], body["reason"]) == ("no_data", "incomplete_period") and "data_from" not in body


def test_unread_day_before_first_numbers_is_incomplete_period_not_history_short(web, db, client):  # noqa: F811
    """День в начале периода еще не читался: неизвестно, с какой даты сервис присылает числа."""
    end = today() - timedelta(days=3)
    put(db, client, "goals", end - timedelta(days=27), end - timedelta(days=15), lambda i: None,
        skip={end - timedelta(days=20)})
    put(db, client, "goals", end - timedelta(days=14), end, _visits)
    body = periods(web)
    assert body["current"]["days_missing"] == 1
    assert (body["status"], body["reason"]) == ("no_data", "incomplete_period") and "data_from" not in body


def test_google_source_keeps_only_no_rows_reason_without_days(web, db, gw, genv, ggw):  # noqa: F811
    """Дней нет, а сохраненные числа Google относятся к прежнему сайту: период пишет «не собирались», а не код строки
    «Здоровья сайта». Причины кроме «сервис ответил без строк» у Google в период не переносятся (решение 876)."""
    cid = _gsc_site(web, db, ggw)
    connect(web, None, ggw)
    db.add(SiteMetric(client_id=cid, source="google_search", subject="sc-domain:old.example.ru", status="ok",
                      data={"clicks": 1}, fetched_at=now()))
    db.commit()
    body = periods(web, "google_search")
    assert (body["status"], body["reason"]) == ("no_data", "not_collected_yet")
