"""Отчет посетителя: публикации компании в ответе открытого API и в PDF, до контакта и после него."""
import re
from xml.sax.saxutils import unescape

import pytest
from test_audit_api import start  # noqa: F401
from test_audit_pages import crawl_of, pg
from test_audit_v2 import cprober, pub, unlock  # noqa: F401

from echo_api import audit_offer_pdf, audit_pdf, audit_publications, audit_sales_pdf, audit_visitor_pdf

ACTIVITY = {"articles": {"d30": 2, "d90": 5, "last": "2026-12-20", "dated": 9, "whole": True},
            "telegram": {"status": "ok", "channel": "shop", "d30": 1, "whole": True, "last": "2026-12-22", "views": [150, 260]},
            "platforms": {"vk": False, "dzen": True, "threads": None}, "vk": {"status": "none"}}


def crawled(activity=ACTIVITY):
    return dict(crawl_of([pg(n, h1=0 if n == 3 else 1) for n in range(30)], found=120), activity=activity)


@pytest.fixture
def words(monkeypatch):
    seen, real = [], audit_pdf.Paragraph

    def paragraph(value, style):
        seen.append(unescape(re.sub(r"<[^>]+>", "", value)))
        return real(value, style)

    for module in (audit_pdf, audit_offer_pdf, audit_sales_pdf, audit_visitor_pdf):
        monkeypatch.setattr(module, "Paragraph", paragraph)

    def take():
        out = " ".join(seen)
        seen.clear()
        assert "ё" not in out
        return out
    return take


def test_conclusion_is_open_and_the_table_comes_after_the_contact(pub, db, cprober, monkeypatch, words):  # noqa: F811
    cprober.crawl_result = crawled()
    d = start(pub, "shop.ru").json()
    said = d["publications"]
    assert said["title"] == "Мы нашли немного ваших публикаций" and said["text"] and said["places"] is None
    path = "/public/audit/%s/pdf" % d["key"]
    assert pub.get(path).status_code == 200
    out = words()
    assert "Публикации: мы нашли немного ваших публикаций" in out and "+30 статей" not in out and "оставьте контакт" in out
    full = unlock(pub, db, d["key"], monkeypatch)["publications"]
    assert said["note"] is None and full["note"].startswith("Число указано для тарифа на 30 статей в месяц")
    assert full["places"][0] == {"name": "Статьи с датой на сайте", "now": "2", "add": "+30 статей"}
    assert [(p["name"], p["now"]) for p in full["places"][1:]] == [
        ("Telegram-канал", "1"), ("ВКонтакте", "На главной не нашли"), ("Дзен", "Ссылка есть"), ("Threads", "Не удалось узнать")]
    assert pub.get(path).content[:5] == b"%PDF-"
    out = words()
    for part in ("01 / ГЛАВНЫЙ ВЫВОД", "02 / ПУБЛИКАЦИИ", "+30 статей", "4 500 – 7 800 просмотров в месяц", "СТРАНИЦЫ САЙТА", "Например: /p3",
                 "Что дальше", "Мы свяжемся с вами", "не обещаем"):
        assert part in re.sub(r" +", " ", out), part
    for never in ("кто прислал", "О чем удобно спросить", "lida-ai.ru", "оставьте контакт", "картах", "до 30", "вы оставили"):
        assert never not in out, never


@pytest.mark.parametrize("activity", [None, "нет"])
def test_report_without_publications_says_nothing_about_them(pub, db, cprober, monkeypatch, words, activity):  # noqa: F811
    cprober.crawl_result = crawled(activity)
    if activity == "нет":  # отчет, собранный до этой правки
        cprober.crawl_result.pop("activity")
    d = start(pub, "shop.ru").json()
    assert d["publications"] is None and d["status"] == "done"
    pub.get("/public/audit/%s/pdf" % d["key"])
    assert "Публикации" not in words()
    unlock(pub, db, d["key"], monkeypatch)
    assert pub.get("/public/audit/%s/pdf" % d["key"]).status_code == 200
    out = words()
    assert "ПУБЛИКАЦИИ" not in out and "ГЛАВНЫЙ ВЫВОД" in out


def test_nothing_found_asks_for_a_contact_not_for_a_sender():
    empty = {"articles": None, "telegram": {"status": "none"}, "vk": {"status": "none"}}
    said = audit_publications.brief(empty, False)
    assert said["title"] == "Ваших публикаций мы не увидели" and said["text"].endswith("Оставьте контакт, посмотрим вместе.")
    opened = audit_publications.brief(empty, True)["text"]
    assert "Оставьте контакт" not in opened and opened.endswith("Посмотрим вместе, когда свяжемся с вами.")
    assert "прислал" in audit_publications._verdict(None, {"status": "none"}, {"status": "none"})[1]


@pytest.mark.parametrize("telegram,vk,lost", [
    ("no_data", "none", "Telegram"), ("unread", "closed", "Telegram"), ("none", "no_data", "ВКонтакте"), ("none", "no_key", "ВКонтакте"),
    ("no_data", "unread", "Telegram и ВКонтакте")])
@pytest.mark.parametrize("articles", [None, {"d30": 1, "d90": 1, "last": "2026-12-20", "dated": 1, "whole": True}])
def test_silent_channel_is_named_and_not_taken_for_few_publications(telegram, vk, lost, articles):
    said = audit_publications.brief({"articles": articles, "telegram": {"status": telegram}, "vk": {"status": vk}}, False)
    assert said["title"] == ("Мы увидели не все ваши публикации" if articles else "Публикации посчитать не удалось")
    assert "%s проверить не удалось" % lost in said["text"] and "увидели немного" not in said["text"]
    assert said["note"] is None and said["text"].count("ВКонтакте") == lost.count("ВКонтакте") + bool(articles and "ВКонтакте" not in lost)


@pytest.mark.parametrize("whole,read_all,part", [(False, False, True), (False, True, False), (True, True, False)])
def test_cut_crawl_says_that_not_every_page_was_read(whole, read_all, part):
    articles = {"d30": 1, "d90": 1, "last": "2026-12-20", "dated": 1, "whole": whole, "read_all": read_all}
    said = audit_publications.brief({"articles": articles, "telegram": {"status": "none"}, "vk": {"status": "none"}}, False)
    assert said["title"] == ("Мы увидели не все ваши публикации" if part else "Мы нашли немного ваших публикаций")
    assert ("прочитали не все страницы сайта" in said["text"]) == part


def test_cut_crawl_without_dated_articles_is_not_called_few():
    channel = {"status": "ok", "channel": "shop", "d30": 3, "whole": True, "last": "2026-12-22", "views": None}
    activity = {"articles": None, "telegram": channel, "vk": {"status": "none"}}
    assert audit_publications.brief(activity, False)["title"] == "Мы нашли немного ваших публикаций"
    said = audit_publications.brief({**activity, "site_cut": True}, False)
    assert said["title"] == "Мы увидели не все ваши публикации" and "могли остаться среди непрочитанных" in said["text"]
    for status in ("none", "no_data"):  # каналов тоже не увидели
        silent = {"articles": None, "telegram": {"status": status}, "vk": {"status": "none"}}
        assert "среди непрочитанных" not in audit_publications.brief(silent, False)["text"]
        assert "могли остаться среди непрочитанных" in audit_publications.brief({**silent, "site_cut": True}, False)["text"]


def test_closed_site_keeps_the_plain_report(words):
    data = {"checks": [{"id": "robots", "group": "site", "title": "Robots", "status": "no_data", "summary": "Нет данных", "detail": "", "fix": None}],
            "totals": {"checks": 1, "ok": 0, "problems": 0, "no_data": 1, "hidden": 0}}
    for status in ("unavailable", "bot_check"):
        assert audit_pdf.render("shop.ru", None, status, data, True, summary={"scores": {}, "counts": {}})[:5] == b"%PDF-"
        assert audit_pdf.SITE[status] in words()


@pytest.mark.parametrize("site,pages,telegram,shown", [
    ("ok", "ok", "none", True), ("ok", "no_data", "none", False), ("ok", "no_data", "ok", True), ("ok", None, "none", False),
    ("unavailable", "ok", "ok", False), ("bot_check", "ok", "ok", False), ("bad_response", "ok", "ok", False)])
def test_unread_site_is_not_called_silent(site, pages, telegram, shown):
    """Не смотрели, значит о публикациях молчим, а не говорим «не увидели»."""
    activity = {"articles": None, "telegram": {"status": telegram}, "vk": {"status": "none"}}
    result = {"activity": activity, "pages": pages and {"status": pages}}
    assert audit_publications.seen(result, site) == (activity if shown else None)


def test_closed_site_says_nothing_about_publications(pub, db, cprober, monkeypatch, words):  # noqa: F811
    cprober.crawl_result = crawled({"articles": None, "telegram": {"status": "none"}, "vk": {"status": "none"}})
    cprober.crawl_result.update(status="no_data", pages=[])
    d = start(pub, "shop.ru").json()
    assert d["publications"] is None
    pub.get("/public/audit/%s/pdf" % d["key"])
    assert "Публикации" not in words()
    assert unlock(pub, db, d["key"], monkeypatch)["publications"] is None
    assert pub.get("/public/audit/%s/pdf" % d["key"]).status_code == 200
    assert "ПУБЛИКАЦИИ" not in words()
