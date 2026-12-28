"""Оповещения команде о диагностиках и заявках с сайта echo-ai.tech (воронка продаж).

Проверка с открытой формы закончилась или посетитель оставил контакт: в чат оповещений команды (alerts) уходит таблица
и кнопка в «Продажи». Самого контакта в тексте нет, только «телефон» или «Telegram»: Telegram зарубежный сервис, а
политика сайта обещает, что данные посетителей за границу не уходят. Контакт сотрудник открывает в карточке заявки.
Проверки сотрудников и заявки, внесенные вручную, сюда не попадают.
"""
import hashlib
import logging

from sqlalchemy.orm import Session

from echo_api import alerts, audit_checks, audit_leads, tg_format
from echo_api.config import get_settings
from echo_api.database import session_factory
from echo_api.domain_names import display_domain
from echo_api.models import AuditReport

LIMIT_SITE = ((86400, 1),)  # об одном сайте раз в сутки: человек проверяет его и до правок, и после
LIMIT_CHECKS = ((3600, 20),)  # всего в час: перебор адресов не забьет чат
LIMIT_REPORT = ((86400, 2),)  # одна заявка: сама и одно исправление номера, дальше видно в карточке
LIMIT_LEADS = ((3600, 30),)
LIMIT_OVER = ((3600, 1),)
CONTACT = {"phone": "оставили телефон", "telegram": "оставили Telegram"}
NOT_SEEN = {"unavailable": "сайт не открылся, оценки нет", "bot_check": "сайт закрыт защитой от роботов, данных мало",
            "bad_response": "сайт ответил ошибкой, данных мало"}
OVER_TEXT = ("Echo AI: с сайта пришло необычно много %s за час. Об остальных за этот час отдельно не сообщаем, "
             "заявки смотрите в «Продажах».")
log = logging.getLogger("echo_api.audit_alerts")


def _result_rows(row: AuditReport) -> list[list[str]]:
    if row.status != "done":
        return [["Проверка", "не завершилась, отчета человек не увидел"]]
    out = [["Проверка", NOT_SEEN[row.site_status]]] if row.site_status in NOT_SEEN else []
    found = audit_checks.summary(row.result, True)
    for name, label in (("seo", "Оценка SEO"), ("geo", "Готовность к нейросетям")):
        value = found["scores"][name]["value"]
        if value is not None:
            out.append([label, "%d из 100" % value])
    if row.site_status == "ok":
        out.append(["Найдено", "ошибок: %d, предупреждений: %d" % (found["counts"]["errors"], found["counts"]["warnings"])])
    return out


def message(row: AuditReport, asks: bool = True) -> tg_format.Alert:
    """asks: форма сейчас спрашивает контакт. Если сбор выключен, человек оставить его не мог."""
    kind = CONTACT[row.contact_kind] if row.contact_kind else None
    title = "Новая заявка с сайта" if kind else "Новая диагностика на сайте"
    rows = [["Сайт", display_domain(row.host)], ["Контакт", kind or ("пока не оставили" if asks else "форма пока не спрашивает")], *_result_rows(row)]
    button = ("Открыть заявку", "/admin/leads?lead=%s" % row.id) if kind else ("Открыть «Продажи»", "/admin/leads")
    return tg_format.Alert(
        "Echo AI: %s. %s." % (title.lower(), "; ".join("%s: %s" % (a, b) for a, b in rows)),
        "<h3>%s</h3>%s" % (tg_format.esc(title), tg_format.table(["Что", "Значение"], rows)), button)


def _tell(db: Session, row: AuditReport) -> None:
    from echo_api import audit_service  # локально: он зовет этот модуль

    asks = bool(audit_service.consent_version(db, get_settings()))
    text = message(row, asks)  # до учета лимитов: он закрывает транзакцию
    if row.contact_kind:
        report = hashlib.sha256(str(row.id).encode()).hexdigest()
        what, items = "заявок", [("report", "tell_report", report, LIMIT_REPORT), ("all", "tell_lead", "all", LIMIT_LEADS)]
    else:
        seen = "ok" if row.status == "done" and row.site_status not in NOT_SEEN else "bad"
        site = hashlib.sha256(("%s|%s" % (seen, row.host)).encode()).hexdigest()
        what, items = "проверок", [("site", "tell_site", site, LIMIT_SITE), ("all", "tell", "all", LIMIT_CHECKS)]
    refused = audit_service.hit_many(db, items)
    if refused is None:
        alerts.send_async(text)
    elif refused[0] == "all" and audit_service.hit(db, "tell_over", what, LIMIT_OVER) is None:
        alerts.send_async(OVER_TEXT % what)


def tell(report_id) -> None:
    """Вызывать после commit проверки или заявки. Своя сессия; сбой оповещения посетителю и отчету не мешает."""
    try:
        with session_factory()() as db:
            row = db.get(AuditReport, report_id)
            if row is None or row.staff_at is not None or row.consent_version == audit_leads.MANUAL:
                return
            _tell(db, row)
    except Exception as e:  # noqa: BLE001 - отчет и заявка уже записаны, оповещение вторично
        log.warning("Оповещение о диагностике с сайта не подготовлено (%s)", type(e).__name__)
