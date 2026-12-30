"""Оповещения команде о диагностиках и заявках с сайта echo-ai.tech (воронка продаж).

Проверка с открытой формы закончилась или посетитель оставил контакт: в чат оповещений команды (alerts) уходит таблица
и кнопка в «Продажи». Самого контакта в тексте нет, только «телефон» или «Telegram»: Telegram зарубежный сервис, а
политика сайта обещает, что контакты посетителей за границу не уходят. Адрес сайта политика называет, но похожий на
имя человека или номер телефона частично скрыт (site_name). Полностью сотрудник видит их в карточке заявки.
Проверки сотрудников и заявки, внесенные вручную, сюда не попадают.
"""
import hashlib
import logging
import re

from sqlalchemy.orm import Session

from echo_api import alerts, audit_checks, audit_leads, tg_format
from echo_api.config import get_settings
from echo_api.database import session_factory
from echo_api.domain_names import shown_host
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

# Имена латиницей; кириллический адрес сначала переводится в нее. Лишнее скрытие безвредно: сайт виден в «Продажах».
_NAMES = frozenset("""
    aleksandr alexander alexandr aleksandra alexandra aleksey aleksei alexey alexei alena alina alla anastasia anastasiya
    anatoliy anatoly andrey andrei anna anton artem artur boris bogdan daria darya denis dina dmitriy dmitry dmitri ekaterina
    elena elizaveta evgeniy evgeny evgenia evgeniya fedor galina georgiy georgy gleb grigoriy grigory igor ilya inna irina
    ivan katerina kirill konstantin ksenia kseniya larisa lev lidia lidiya ludmila lyudmila lubov lyubov maksim maxim
    margarita maria mariya marina mihail mikhail nadezhda natalia natalya nataliya nikita nikolay nikolai nina oksana oleg
    olga pavel petr polina roman ruslan semen sergey sergei sofia sofya stanislav stepan svetlana tamara tatiana tatyana
    timofey timur vadim valentin valentina valeriy valery valeria valeriya vasiliy vasily vera veronika victor viktor
    victoria viktoria viktoriya vitaliy vitaly vladimir vladislav vyacheslav yakov yana yaroslav yulia yuliya yuri yuriy
    zhanna zoya""".split())
_SURNAME = re.compile(r"[a-z]{2,}(ov|ova|ev|eva|yov|yova|skiy|skij|sky|skaya|enko|chuk)")
_SURNAME_AFTER_NAME = re.compile(r"[a-z]{2,}(in|ina|uk|yuk|ko|yan|ich|dze|shvili)")
_LATIN = str.maketrans({
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "\u0451": "e", "ж": "zh", "з": "z", "и": "i",
    "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "c", "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu",
    "я": "ya"})


def _personal(label: str) -> bool:
    if len(re.sub(r"\D", "", label)) >= 7:
        return True  # номер телефона
    for word in re.findall(r"[a-z]+", label.translate(_LATIN)):
        if word in _NAMES or _SURNAME.fullmatch(word):
            return True
        if any(word.startswith(n) and _SURNAME_AFTER_NAME.fullmatch(word[len(n):]) for n in _NAMES):
            return True  # ivanfomin
        if any(word.endswith(n) and (_SURNAME.fullmatch(word[:-len(n)]) or _SURNAME_AFTER_NAME.fullmatch(word[:-len(n)]))
               for n in _NAMES):
            return True  # petrovivan
    return False


def site_name(host: str) -> str:
    """Адрес сайта для чата: ivan-petrov.ru -> iv***.ru, 79990000000.ru -> 79***.ru, company.ru как есть."""
    *labels, zone = shown_host(host).split(".")
    return ".".join([*(x[:2] + "***" if _personal(x) else x for x in labels), zone])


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
    if row.is_test:
        kind, title = "пробный номер", "Пробная заявка с сайта"
    else:
        title = "Новая заявка с сайта" if kind else "Новая диагностика на сайте"
    rows = [["Сайт", site_name(row.host)], ["Контакт", kind or ("пока не оставили" if asks else "форма пока не спрашивает")],
            *_result_rows(row)]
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
