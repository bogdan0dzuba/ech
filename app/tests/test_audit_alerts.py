"""Оповещения команде о диагностиках и заявках с сайта: что уходит, чего в тексте нет, пределы, сбой Telegram."""
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import delete, select, update
from test_admin_team import boss  # noqa: F401 - фикстура
from test_audit_api import Deferred, lead, leads_on, other, prober, pub, start  # noqa: F401 - фикстуры
from test_audit_pages import crawl_of, pg
from test_audit_v2 import CrawlingProber
from test_sales_audit import H
from test_sales_audit import run as staff_check

from echo_api import alerts, audit_alerts, audit_service, tg_format
from echo_api.database import session_factory
from echo_api.domain_names import ascii_domain
from echo_api.main import app
from echo_api.models import AuditHit, AuditReport


@pytest.fixture(autouse=True)
def real_alerts(site_alerts_silent, monkeypatch):
    monkeypatch.setattr(audit_alerts, "alerts", alerts)


@pytest.fixture
def told(monkeypatch):
    sent = []
    monkeypatch.setattr(alerts, "send_async", sent.append)
    return sent


def rid(db, host):
    return db.scalar(select(AuditReport.id).where(AuditReport.host == host))


def test_check_without_contact_is_told_once_with_the_score(pub, db, told, leads_on):  # noqa: F811
    crawler = CrawlingProber(crawl_of([pg(1)]))
    app.dependency_overrides[audit_service.get_prober] = lambda: crawler
    body = start(pub, "example.ru").json()
    assert len(told) == 1 and isinstance(told[0], tg_format.Alert)
    scores = body["summary"]["scores"]
    for words in ("новая диагностика на сайте", "Сайт: example.ru", "Контакт: пока не оставили",
                  "Оценка SEO: %d из 100" % scores["seo"]["value"], "Готовность к нейросетям: %d из 100" % scores["geo"]["value"],
                  "ошибок: %(errors)d, предупреждений: %(warnings)d" % body["summary"]["counts"]):
        assert words in told[0], words
    assert "<td>пока не оставили</td>" in told[0].rich and told[0].button == ("Открыть «Продажи»", "/admin/leads")
    assert body["key"] not in told[0] + told[0].rich


def test_closed_form_is_not_called_a_refusal(pub, told):  # noqa: F811
    start(pub)
    assert "Контакт: форма пока не спрашивает" in told[0]


def test_lead_is_told_without_the_contact(pub, db, told, leads_on):  # noqa: F811
    kind, value, words = "phone", "+7 999 000-00-01", "оставили телефон"
    key = start(pub, "xn--e1afmkfd.xn--p1ai").json()["key"]
    told.clear()
    assert lead(pub, key, kind, value).status_code == 200
    assert len(told) == 1 and "новая заявка с сайта" in told[0] and words in told[0] and "Сайт: пример.рф" in told[0]
    assert told[0].button == ("Открыть заявку", "/admin/leads?lead=%s" % rid(db, "xn--e1afmkfd.xn--p1ai"))
    # номер заявки случайный и сам может содержать «999»: его из сверки убираем
    everything = (told[0] + told[0].rich + str(told[0].button)).replace(str(rid(db, "xn--e1afmkfd.xn--p1ai")), "")
    for secret in ("999", "0001", key):
        assert secret not in everything
    assert lead(pub, key, kind, value).status_code == 200  # повтор того же контакта
    assert len(told) == 1
    assert lead(pub, key, kind, "+7 999 000-00-02").status_code == 200  # исправил номер: заявка новая
    assert len(told) == 2
    assert lead(pub, key, kind, "+7 999 000-00-03").status_code == 200  # перебор номеров чат не забивает
    assert len(told) == 2


def test_same_site_is_told_once_a_day_even_from_a_ready_copy(pub, db, told):  # noqa: F811
    start(pub)
    start(other("203.0.113.9"))  # готовый результат, проверки нет
    assert len(told) == 1
    db.execute(delete(AuditHit))
    db.commit()
    start(other("203.0.113.10"))
    assert len(told) == 2  # сутки прошли: о готовой копии тоже сообщаем


def test_site_that_opened_after_a_failure_is_told_again(pub, prober, told):  # noqa: F811
    good, prober.result = prober.result, {"status": "unavailable", "reason_code": "timeout"}
    start(pub)
    assert "сайт не открылся, оценки нет" in told[0] and "из 100" not in told[0] and "Найдено" not in told[0]
    prober.result = good
    start(pub)
    assert len(told) == 2 and "не открылся" not in told[1]


def test_broken_check_is_told_honestly(pub, prober, told):  # noqa: F811
    prober.error = RuntimeError("сбой")
    start(pub)
    assert len(told) == 1 and "не завершилась, отчета человек не увидел" in told[0]
    prober.error = None
    start(pub)
    assert len(told) == 2 and "не завершилась" not in told[1]


def test_check_cut_off_by_the_time_limit_is_silent(pub, db, prober, told, monkeypatch):  # noqa: F811
    def slow(_url):
        db.execute(update(AuditReport).values(status="failed", error_code="timeout"))  # как reap() посреди проверки
        db.commit()
        return prober.result

    app.dependency_overrides[audit_service.get_prober] = lambda: slow
    start(pub)
    assert db.scalar(select(AuditReport.status)) == "failed" and told == []


def test_finished_check_does_not_touch_a_neighbour(pub, db, told):  # noqa: F811
    runner = app.dependency_overrides[audit_service.get_runner]
    app.dependency_overrides[audit_service.get_runner] = Deferred
    start(pub, "first.ru")
    db.execute(update(AuditReport).values(status="running"))
    db.commit()
    app.dependency_overrides[audit_service.get_runner] = runner
    start(pub, "second.ru")
    assert db.scalar(select(AuditReport.status).where(AuditReport.host == "first.ru")) == "running"
    assert len(told) == 1


@pytest.mark.parametrize("host,shown", [
    ("ivan-petrov.ru", "iv***.ru"), ("ivanpetrov.ru", "iv***.ru"), ("petrova.com", "pe***.com"), ("ivanfomin.ru", "iv***.ru"),
    ("petrovivan.ru", "pe***.ru"), ("fominivan.ru", "fo***.ru"), ("divan.ru", "divan.ru"),
    ("dr-olga.ru", "dr***.ru"), ("a-kovalenko.ru", "a-***.ru"), ("79990000001.ru", "79***.ru"), ("8-999-000-01.ru", "8-***.ru"),
    ("ivan-petrov.tilda.ws", "iv***.tilda.ws"), ("blog.sidorov.com.ru", "blog.si***.com.ru"),
    ("иван-щукин.рф", "ив***.рф"), ("п\u0451тр-ильин.рф", "п\u0451***.рф"), ("пример.рф", "пример.рф"), ("filtromir.ru", "filtromir.ru"), ("okna-24.ru", "okna-24.ru"),
    ("999000.ru", "999000.ru"), ("magazin-dverey.ru", "magazin-dverey.ru"), ("romantika.ru", "romantika.ru"),
    ("echo-ai.tech", "echo-ai.tech")])
def test_personal_site_name_is_masked(host, shown):
    assert audit_alerts.site_name(ascii_domain(host)) == shown


def test_personal_site_name_never_reaches_the_chat(pub, told):  # noqa: F811
    start(pub, "ivan-petrov.ru")
    assert "Сайт: iv***.ru" in told[0] and "petrov" not in told[0] + told[0].rich + str(told[0].button)


def test_deleted_report_is_silent(db, told, caplog):
    audit_alerts.tell(uuid.uuid4())
    assert told == [] and caplog.records == []


def test_staff_checks_and_manual_leads_are_silent(boss, db, told, prober, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ECHO_SALES_WORKSPACE", "on")
    staff_check(boss)
    r = boss.post("/api/admin/sales", headers=H, json={"site": "manual.ru", "contact_kind": "phone", "source": "call",
                                                       "contact": "+79990000003", "asked": True})
    assert r.status_code == 201, r.text
    assert db.query(AuditReport).count() == 2 and told == []


def test_flood_is_named_once_and_leads_have_their_own_limit(pub, db, told, leads_on, monkeypatch):  # noqa: F811
    monkeypatch.setattr(audit_alerts, "LIMIT_CHECKS", ((3600, 2),))
    monkeypatch.setattr(audit_alerts, "LIMIT_LEADS", ((3600, 1),))
    keys = [start(pub, "site%d.ru" % i).json()["key"] for i in range(5)]
    assert len(told) == 3 and told[2] == audit_alerts.OVER_TEXT % "проверок"
    told.clear()
    for i, key in enumerate(keys[:3]):
        assert lead(pub, key, value="+7999000000%d" % i).status_code == 200
    assert len(told) == 2 and "новая заявка" in told[0] and told[1] == audit_alerts.OVER_TEXT % "заявок"
    db.execute(update(AuditHit).values(at=AuditHit.at - timedelta(hours=2)))
    db.commit()
    start(other("203.0.113.11"), "later.ru")
    assert len(told) == 3 and "новая диагностика" in told[2]  # час прошел: сообщаем снова


def test_failed_alert_does_not_touch_report_or_lead(pub, db, leads_on, monkeypatch):  # noqa: F811
    def broken(_text):
        raise RuntimeError("Telegram")

    monkeypatch.setattr(alerts, "send_async", broken)
    key = start(pub).json()["key"]
    r = lead(pub, key)
    assert r.status_code == 200 and r.json()["full"]


def test_told_only_after_the_report_is_saved(pub, told, monkeypatch):  # noqa: F811
    seen = []

    def look(_text):
        with session_factory()() as fresh:
            seen.append(fresh.scalar(select(AuditReport.status)))

    monkeypatch.setattr(alerts, "send_async", look)
    queue = Deferred()
    app.dependency_overrides[audit_service.get_runner] = lambda: queue
    start(pub)
    assert seen == []  # проверка еще в очереди
    queue.run()
    assert seen == ["done"]


@pytest.mark.parametrize("host", ["ab--cd.ru", "r3---sn.example.ru", "xn--a.ru", "xn--zzzzzz.ru"])
def test_name_that_idna_refuses_breaks_neither_chat_nor_sales(pub, db, told, leads_on, boss, monkeypatch, host):  # noqa: F811
    """Форма такие имена принимает: одна проверка не должна закрыть команде «Продажи»."""
    monkeypatch.setenv("ECHO_SALES_WORKSPACE", "on")
    key = start(pub, host).json()["key"]
    assert len(told) == 1 and f"Сайт: {host}" in told[0]
    assert [x["domain"] for x in boss.get("/api/admin/sales").json()["site"]["without"]] == [host]
    assert lead(pub, key, "phone", "+7 999 000-00-01").status_code == 200
    assert len(told) == 2 and f"Сайт: {host}" in told[1]
    page = boss.get("/api/admin/sales")
    assert page.status_code == 200 and [x["domain"] for x in page.json()["page"]["items"]] == [host]
