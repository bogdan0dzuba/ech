"""«Написать нам» из кабинета: шаг подключения и страница помощи (Issue #560, docs/HELP.md).

Обращение уходит письмом на ящик команды `mail.SUPPORT`, там его читают и оттуда отвечают (решение Кати 29.12.2026).
Слова клиента и контакты есть только в письме: у нас остается строка журнала `help.sent` с шагом и кодом отказа, ее id
это номер обращения, по этим же строкам считается предел. В Telegram уходит только уведомление «пришло письмо» с
адресом сайта и шагом, без слов клиента и контактов (правило `alerts`).

Номер человек видит, только если Postbox письмо принял. Не принял: строки журнала нет, предел не потрачен, кабинет
предлагает написать на почту самому. Номер берем из счетчика журнала заранее, а строку пишем после письма: пока оно
идет, держим только свой замок проекта, и сохранение сайта или вход человека его не ждут.
"""
import logging
import re
from datetime import timedelta

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictStr
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from echo_api import alert_sites, alerts, mail, owner_guard, tg_format
from echo_api.api_routes import Current, current
from echo_api.config import Settings, get_settings
from echo_api.database import get_db
from echo_api.db_locks import client_first, person_first
from echo_api.email_routes import get_mailer
from echo_api.models import AuditLog, Site, now

log = logging.getLogger("echo_api.help_requests")
router = APIRouter()

ACTION = "help.sent"
NOTE_MAX = 2000
LIMITS = ((timedelta(hours=1), 5), (timedelta(days=1), 15))  # на проект
LOCK = 560  # пространство advisory-замка: одно обращение проекта за раз
# темы помощи кабинета (web/src/help.ts, TopicId) словами для команды
STEPS = {
    "start": "С чего начать", "connect": "Подключения", "site": "Сайт", "yandex": "Доступ к Яндексу",
    "metrika": "Яндекс Метрика", "webmaster": "Яндекс Вебмастер", "google": "Google",
    "access": "Подключение блога WordPress", "repo": "Сайт на GitHub", "blog": "Блог на адресе сайта",
    "brief": "О компании", "strategy": "Стратегия", "articles": "Статьи", "results": "Результаты",
    "sitework": "Правки сайта", "notify": "Уведомления", "account": "Вход и аккаунт",
}
ENGINES = {"wordpress": "WordPress", "tilda": "Tilda", "bitrix": "1С-Битрикс", "static": "статический сайт",
           "other": "другая система"}
_CODE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


class HelpInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    step: StrictStr
    code: StrictStr | None = None  # последний отказ кабинета на этом шаге
    note: StrictStr


def _clean(note: str) -> str:
    return _CONTROL.sub(" ", note.replace("\r\n", "\n")).encode("utf-8", "ignore").decode().strip()


def _refused(code: str, status: int, retry_after: int | None = None) -> JSONResponse:
    if retry_after is None:
        return JSONResponse({"error": code}, status_code=status)
    return JSONResponse({"error": code, "retry_after": retry_after}, status_code=status,
                        headers={"Retry-After": str(retry_after)})


def _wait(db: Session, client_id) -> int | None:
    """Сколько секунд ждать, если предел исчерпан."""
    at = now()
    for period, limit in LIMITS:
        count, first = db.execute(select(func.count(), func.min(AuditLog.created_at)).where(
            AuditLog.client_id == client_id, AuditLog.action == ACTION, AuditLog.created_at > at - period)).one()
        if count >= limit:
            return max(1, int((first + period - at).total_seconds()))
    return None


def letter(number: int, cur: Current, site: Site | None, step: str, code: str | None, note: str,
           origin: str) -> tuple[str, str, str | None]:
    """(тема, текст, кому ответить). Слова клиента последними: что бы он ни написал, данные сверху наши."""
    user, email = cur.user, cur.user.email or cur.user.yandex_email
    reply = email if mail.valid_address(email) else None
    where = alert_sites.site_name(site.url if site else None, cur.client.slug)
    facts = [
        ("Сайт", "%s, %s" % (site.url, ENGINES.get(site.engine, "система не определена")) if site else "еще не указан"),
        ("Шаг", STEPS[step]), ("Последняя ошибка", code or "кабинет не передал"),
        ("Кому ответить", email or ("почты нет, логин Яндекса %s" % user.yandex_login if user.yandex_login
                                    else "почты в аккаунте нет, смотрите текст ниже")),
        ("Карточка клиента", "%s/admin/clients/%s" % (origin.rstrip("/"), cur.client.id))]
    body = "%s\n\nКлиент видит номер %d и ждет ответа в течение рабочего дня.%s\n\nЧто пишет клиент:\n\n%s\n" % (
        "\n".join("%s: %s" % f for f in facts), number,
        " Ответ на это письмо уйдет клиенту."
        if reply else " Кнопкой «Ответить» клиенту не написать: см. «Кому ответить».", note)
    return "Обращение № %d: %s, %s" % (number, where[:100], STEPS[step]), body, reply


def notice(number: int, where: str, step: str, client_id) -> tg_format.Alert:
    title, foot = "Клиент просит помощи", "Прочитайте и ответьте в почте %s." % mail.SUPPORT
    rows = [("Сайт", where), ("Шаг", STEPS[step]), ("Обращение", "№ %d" % number)]
    plain = "Echo AI: %s. %s. %s" % (title.lower(), "; ".join("%s: %s" % r for r in rows), foot)
    rich = "<h3>%s</h3>%s" % (tg_format.esc(title), tg_format.table(["Что", "Значение"], rows))
    if link := alert_sites.client_link(client_id):
        plain += "\nОткрыть: " + link
        rich += "<p>%s</p>" % alert_sites.anchor(link, alert_sites.OPEN % where)
    return tg_format.Alert(plain, rich + "<footer>%s</footer>" % tg_format.esc(foot))


@router.post("/api/help", status_code=201)
def send_help(body: HelpInput, cur: Current = Depends(current), db: Session = Depends(get_db),
              settings: Settings = Depends(get_settings), sender=Depends(get_mailer)):
    note = _clean(body.note)
    if not note or len(note) > NOTE_MAX:
        return _refused("note_too_long" if note else "note_required", 422)
    if body.step not in STEPS:
        return _refused("step_unknown", 422)
    code = body.code if body.code and _CODE.fullmatch(body.code) else None
    # не ждем: пока идет первое письмо, второй запрос проекта не держит соединение с базой
    if not db.scalar(select(func.pg_try_advisory_xact_lock(LOCK, func.hashtext(str(cur.client.id))))):
        return _refused("help_busy", 429, 10)
    if wait := _wait(db, cur.client.id):
        return _refused("rate_limited", 429, wait)
    number = db.scalar(text("SELECT nextval(pg_get_serial_sequence('audit_log', 'id')::regclass)"))
    client_id, user_id = cur.client.id, cur.user.id
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    where = alert_sites.site_name(site.url if site else None, cur.client.slug)
    subject, body_text, reply = letter(number, cur, site, body.step, code, note, settings.app_origin)
    try:
        sender(mail.SUPPORT, subject, body_text, reply_to=reply)
    except mail.MailError as e:
        log.error("Обращение клиента не ушло письмом: %s", type(e).__name__)
        return _refused("help_unavailable", 503)
    try:
        person_first(db, user_id)
        client_first(db, client_id)
        db.add(AuditLog(id=number, client_id=client_id, actor_user_id=user_id, actor_role="client", action=ACTION,
                        object_id="", detail={"step": body.step, "code": code}, created_at=now()))
        owner_guard.commit_anyway(db)
    except SQLAlchemyError as e:  # письмо уже у команды: человеку говорим правду, теряется только строка журнала
        db.rollback()
        log.error("Обращение %d ушло письмом, но в журнал не записано: %s", number, type(e).__name__)
    alerts.send_async(notice(number, where, body.step, client_id))
    return {"number": number}
