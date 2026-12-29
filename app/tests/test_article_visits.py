"""Полное окно и принадлежность источника для списка визитов по статьям."""

from datetime import date
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from echo_api import article_contribution_routes as routes


def connection():
    return SimpleNamespace(execute=lambda query: SimpleNamespace(all=lambda: [(1, 21), (2, 22), (3, 23)]))


def test_visits_use_client_scope_and_complete_days(monkeypatch):
    client = SimpleNamespace(client=SimpleNamespace(id=42), support=None)
    calls = []
    monkeypatch.setattr(routes.analytics_scope, "today_msk", lambda: date(2026, 12, 19))

    def view(db, client_id, first, last, hide_google):
        calls.append((client_id, first, last, hide_google))
        return {"metrika": {"status": "ok", "to": last.isoformat(), "site": {"visits": 10}}}

    monkeypatch.setattr(routes.article_days, "view", view)
    monkeypatch.setattr(
        routes.article_results,
        "site_pages",
        lambda db, cid: (
            [
                (1, "https://example.test/a", date(2026, 1, 1)),
                (2, "https://example.test/b", date(2026, 1, 1)),
                (3, "https://example.test/c", date(2026, 12, 10)),
            ]
            if cid == 42
            else []
        ),
    )
    monkeypatch.setattr(
        routes.article_days,
        "_page_sums",
        lambda db, cid, first, last: [
            SimpleNamespace(source="metrika", publication_id=1, visits=4),
            SimpleNamespace(source="google_search", publication_id=2, visits=99),
        ],
    )
    result = routes.get_article_visits("28", client, connection())
    assert calls == [(42, date(2026, 11, 19), date(2026, 12, 16), True)]
    assert [row["visits"] for row in result["items"]] == [4, 0, None]
    assert result["status"] == "ok"
    assert [r["article_id"] for r in result["items"]] == ["21", "22", "23"]


def test_incomplete_window_never_returns_partial_or_zero(monkeypatch):
    client = SimpleNamespace(client=SimpleNamespace(id=8), support=None)
    monkeypatch.setattr(routes.analytics_scope, "today_msk", lambda: date(2026, 12, 19))
    monkeypatch.setattr(
        routes.article_days, "view", lambda *a, **k: {"metrika": {"status": "no_data", "reason": "days_missing"}}
    )
    monkeypatch.setattr(
        routes.article_results, "site_pages", lambda *a: [(1, "https://example.test/a", date(2026, 1, 1))]
    )
    result = routes.get_article_visits("28", client, connection())
    assert result["reason"] == "days_missing"
    assert result["items"][0]["visits"] is None
    with pytest.raises(HTTPException):
        routes.get_article_visits("7", client, connection())


def test_article_whose_address_is_taken_has_no_number(monkeypatch):
    """Адрес занят новой статьей (Issue #928): у прежней не ноль и не часть окна до выхода новой, а «нет данных»."""
    client = SimpleNamespace(client=SimpleNamespace(id=42), support=None)
    monkeypatch.setattr(routes.analytics_scope, "today_msk", lambda: date(2026, 12, 19))
    monkeypatch.setattr(routes.article_days, "view", lambda db, cid, first, last, hide_google: {
        "metrika": {"status": "ok", "to": last.isoformat(), "site": {"visits": 100}}})
    monkeypatch.setattr(routes.article_results, "site_pages", lambda db, cid: [
        (1, "https://www.example.test/a", date(2026, 12, 1)), (2, "https://example.test/a/", date(2026, 1, 1)),
        (3, "https://example.test/c", date(2026, 1, 1))])
    monkeypatch.setattr(routes.article_days, "_page_sums", lambda *a: [
        SimpleNamespace(source="metrika", publication_id=2, visits=51)])
    items = routes.get_article_visits("28", client, connection())["items"]
    assert [row["visits"] for row in items] == [None, None, 0]


def test_unnamed_pages_are_not_zero(monkeypatch):
    """Метрика назвала не все страницы (Issue #1926): у статьи без визитов нет данных, у другой число «не меньше»."""
    client = SimpleNamespace(client=SimpleNamespace(id=42), support=None)
    monkeypatch.setattr(routes.analytics_scope, "today_msk", lambda: date(2026, 12, 19))
    monkeypatch.setattr(routes.article_days, "view", lambda db, cid, first, last, hide_google: {
        "metrika": {"status": "ok", "to": last.isoformat(), "site": {"visits": 10}, "unnamed": {"visits": 5}}})
    monkeypatch.setattr(routes.article_results, "site_pages", lambda *a: [
        (1, "https://example.test/a", date(2026, 1, 1)), (2, "https://example.test/b", date(2026, 1, 1))])
    monkeypatch.setattr(routes.article_days, "_page_sums", lambda *a: [
        SimpleNamespace(source="metrika", publication_id=1, visits=4)])
    result = routes.get_article_visits("28", client, connection())
    assert result["unnamed"] == 5 and [row["visits"] for row in result["items"]] == [4, None]
