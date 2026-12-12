"""Отчет аудита из результата пробы (решение 59): честность, открытая треть, итоги."""
import json

import pytest

from echo_api import audit_checks as ac

GOOD = {
    "checked_at": "2026-12-09T10:00:00Z", "status": "ok", "url": "https://example.ru",
    "response": {"status": 200, "redirects": [], "elapsed_ms": 400},
    "engine": {"value": "wordpress"}, "metrika": {"status": "found", "ids": ["12345678"]},
    "noindex": {"status": "ok", "noindex": False, "reasons": []},
    "https": {"status": "ok", "final_https": True, "http_redirects_to_https": True},
    "robots": {"status": "ok", "exists": True, "blocks_all": False, "blocks_yandex": False, "sitemaps": []},
    "sitemap": {"status": "ok", "exists": True, "url": "https://example.ru/sitemap.xml", "entries": 40},
}


def ids(stored, status):
    return [c["id"] for c in stored["checks"] if c["status"] == status]


def test_healthy_site_has_no_problems():
    s = ac.build(GOOD)
    assert s["site_status"] == "ok"
    assert [c["id"] for c in s["checks"]] == ["robots", "https", "sitemap", "noindex", "metrika", "response", "speed", "engine"]
    assert ids(s, "problem") == [] and ids(s, "no_data") == []
    assert s["totals"] == {"checks": 8, "ok": 8, "problems": 0, "no_data": 0, "shown": 3, "hidden": 5,
                           "groups": {"site": {"checks": 8, "problems": 0}}}
    assert all(c["group"] == "site" and 1 <= c["weight"] <= 10 for c in s["checks"])


def test_problems_are_found_and_counted():
    bad = dict(GOOD, robots=dict(GOOD["robots"], blocks_all=True), sitemap={"status": "ok", "exists": False},
               noindex={"status": "ok", "noindex": True, "reasons": ["meta"]},
               https={"status": "ok", "final_https": True, "http_redirects_to_https": False},
               metrika={"status": "not_found_in_html", "ids": []})
    s = ac.build(bad)
    assert ids(s, "problem") == ["robots", "https", "sitemap", "noindex"]
    assert ids(s, "no_data") == ["metrika"]  # в коде главной не найден, внешние скрипты не проверялись: не «проблема»
    assert s["totals"]["problems"] == 4
    assert all(c["fix"] for c in s["checks"] if c["status"] == "problem")


def test_unchecked_or_unknown_is_never_counted_as_ok():
    s = ac.build(dict(GOOD, https={"status": "ok", "final_https": True, "http_redirects_to_https": None,
                                   "http_note": "нет данных: Сайт не ответил вовремя"}, engine={"value": "unknown"}))
    assert ids(s, "no_data") == ["https", "engine"] and s["totals"]["ok"] == 6


def test_no_data_is_not_a_problem_and_not_ok():
    cut = dict(GOOD, robots={"status": "no_data", "reason": "robots.txt ответил кодом 500"},
               metrika={"status": "not_determined", "ids": [], "reason": "Счетчик может быть внутри тег-менеджера"})
    s = ac.build(cut)
    assert ids(s, "no_data") == ["robots", "metrika"]
    assert s["totals"]["problems"] == 0 and s["totals"]["ok"] == 6
    assert next(c for c in s["checks"] if c["id"] == "robots")["summary"].startswith("Нет данных")


def test_unavailable_site_is_all_no_data():
    dead = {"checked_at": "2026-12-09T10:00:00Z", "status": "unavailable", "reason_code": "dns",
            "reason": "Имя сайта не разрешается"}
    for block in ("engine", "metrika", "https", "robots", "sitemap", "noindex"):
        dead[block] = {"status": "no_data", "reason": "Имя сайта не разрешается"}
    s = ac.build(dead)
    assert s["site_status"] == "unavailable"
    assert s["totals"]["problems"] == 0 and s["totals"]["no_data"] >= 7


def test_garbage_probe_result_does_not_raise():
    for junk in (None, {}, [], "x", {"status": "ok", "robots": 5, "https": None, "response": {"status": "x"}}):
        s = ac.build(junk)
        assert len(s["checks"]) == 8 and s["totals"]["problems"] == 0


def test_error_page_is_a_problem_but_engine_stays_no_data():
    s = ac.build(dict(GOOD, status="bad_response", response={"status": 503, "redirects": [], "elapsed_ms": 100},
                      engine={"status": "no_data", "value": None, "reason": "Главная ответила кодом 503"}))
    assert next(c for c in s["checks"] if c["id"] == "response")["status"] == "problem"
    assert next(c for c in s["checks"] if c["id"] == "engine")["status"] == "no_data"
    assert next(c for c in s["checks"] if c["id"] == "speed")["status"] == "no_data"


def test_preview_reveals_most_noticeable_third_without_details():
    s = ac.build(dict(GOOD, noindex={"status": "ok", "noindex": True, "reasons": ["meta"]},
                      sitemap={"status": "ok", "exists": False}, metrika={"status": "not_found_in_html", "ids": []}))
    assert s["preview_ids"] == ["noindex", "sitemap", "robots"]  # проблемы по весу (10, 6), затем самая заметная из «в порядке»
    p = ac.preview(s)
    assert [c["id"] for c in p["checks"]] == s["preview_ids"]
    assert all(set(c) == {"id", "group", "title", "status", "summary", "severity"} for c in p["checks"])
    assert p["totals"]["problems"] == 2 and p["totals"]["shown"] == 3 and p["totals"]["hidden"] == 5
    text = json.dumps(p, ensure_ascii=False)
    assert "speed" not in text and "weight" not in text and "detail" not in text and "fix" not in text
    f = ac.full(s)
    assert f["totals"]["hidden"] == 0 and len(f["checks"]) == 8 and all("weight" not in c for c in f["checks"])


def test_registry_is_extensible_and_third_scales(monkeypatch):
    monkeypatch.setattr(ac, "REGISTRY", list(ac.REGISTRY))
    for n in range(12):
        ac.check("geo%d" % n, "geo", 3 + n % 7)(lambda r, n=n: ac._check("geo%d" % n, "T", ac.PROBLEM if n < 2 else ac.OK, "s", "d", "f"))
    s = ac.build(GOOD)
    assert s["totals"]["checks"] == 20 and s["totals"]["shown"] == 7 and len(s["preview_ids"]) == 7  # треть, вверх
    assert s["totals"]["groups"]["geo"] == {"checks": 12, "problems": 2}
    assert set(s["preview_ids"][:2]) == {"geo0", "geo1"}  # проблемы первыми
    with pytest.raises(ValueError):
        ac.check("geo0", "geo", 5)  # повтор id
    with pytest.raises(ValueError):
        ac.check("x", "other", 5)
    with pytest.raises(ValueError):
        ac.check("y", "site", 11)


def test_broken_check_becomes_no_data(monkeypatch):
    monkeypatch.setattr(ac, "REGISTRY", list(ac.REGISTRY))

    def boom(r):
        raise RuntimeError("x")

    ac.check("boom", "geo", 5)(boom)
    c = next(c for c in ac.build(GOOD)["checks"] if c["id"] == "boom")
    assert c["status"] == "no_data" and c["group"] == "geo"
