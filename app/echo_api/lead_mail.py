"""Почта в заявке бесплатной диагностики: письмо с отчетом и согласие на советы и предложения (Refs #626, #202).

Почту человек указывает по желанию, рядом с телефоном или именем в Telegram. Она живет ровно столько, сколько заявка:
строку audit_mail при отзыве, по сроку и при замене заявки стирает база (функция erase_audit_lead_history), где бы
заявку ни убрали. Адрес зашифрован, как контакт.

Два разных согласия:
- на одно письмо с отчетом: называет основной текст согласия (версия не раньше MAIL_SINCE);
- на советы и предложения Echo AI: своя пустая галочка и свой текст (NEWS_VERSION). Оно действует, только когда
  человек подтвердил его кнопкой по ссылке из письма: чужой адрес в форму может вписать кто угодно.

Ссылки из письма подписаны ключом OAUTH_STATE_KEY и ведут на одну строку audit_mail: сменили адрес в заявке, прежняя
ссылка новый адрес не подпишет. Открытие ссылки (GET) ничего не меняет, меняет только кнопка (POST).
Самих рассылок пока нет. Кто будет их писать, берет адреса только через `subscribed`.
"""
import base64
import binascii
import contextlib
import hashlib
import hmac
import logging
import threading
import uuid
from html import escape

from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from echo_api import access, crypto, mail, mail_templates, yandex_oauth
from echo_api.config import get_settings
from echo_api.database import get_db, session_factory
from echo_api.email_auth import normalize_email
from echo_api.mail_unsubscribe import page
from echo_api.models import AppUser, AuditMail, AuditReport, now

MAIL_SINCE = "2026-12-30"  # с какой версии согласия текст называет почту (site/consent.mjs, CONSENT.version)
NEWS_VERSION = "2026-12-30"  # версия текста согласия на письма (site/consent.mjs, NEWS.version)
LIMIT_TO = ((86400, 3),)  # писем с отчетом на один адрес в сутки: чужой ящик формой не завалить
LIMIT_ALL = ((3600, 20), (86400, 40))  # всего с сайта: до 1240 в месяц, остальное из 2000 бесплатных кодам входа
CONFIRM, STOP = "/mail/news/confirm", "/mail/news/stop"
MAC_BYTES = 16
router = APIRouter()
log = logging.getLogger("echo_api.lead_mail")


def named_in(version: str | None) -> bool:
    """Согласие этой версии называет почту. Версия это дата ГГГГ-ММ-ДД, служебные слова сюда не попадают."""
    return MAIL_SINCE <= (version or "") < "3"


# ---------------------------------------------------------------- запись и удаление

def attach(db: Session, row: AuditReport, address: str, news: bool) -> uuid.UUID:
    """Записать почту в новую заявку. Вызывает submit_lead под блокировкой отчета, commit за ним."""
    db.execute(delete(AuditMail).where(AuditMail.report_id == row.id))
    item = AuditMail(id=uuid.uuid4(), report_id=row.id, state="unknown", news_version=NEWS_VERSION if news else None)
    item.email_enc = crypto.encrypt(address, item.id, "audit", "email")
    db.add(item)
    return item.id


def of(db: Session, report_id) -> AuditMail | None:
    return db.scalar(select(AuditMail).where(AuditMail.report_id == report_id))


def known(db: Session, report_id, address: str, news: bool) -> bool:
    """Повтор заявки ничего не добавляет: эта почта уже записана, а согласие на письма не просят или оно уже есть."""
    item = of(db, report_id)
    try:
        return (item is not None and address_of(item) == address
                and (not news or news_state(item) in ("waiting", "on")))
    except crypto.KeyUnavailable:
        raise
    except crypto.CryptoError:
        return False


def address_of(item: AuditMail) -> str:
    return crypto.decrypt(item.email_enc, item.id, "audit", "email")


def mask(address: str) -> str:
    name, _, host = address.partition("@")
    return "%s***@%s" % (name[:2] if len(name) > 2 else name[:1], host)


def news_state(item: AuditMail) -> str:
    """none: не соглашался; waiting: отметил, но не подтвердил из письма; on: можно писать; off: отписался."""
    if item.news_version is None:
        return "none"
    if item.stopped_at is not None:
        return "off"
    return "on" if item.confirmed_at is not None else "waiting"


def view(item: AuditMail | None) -> dict | None:
    if item is None:
        return None
    try:
        shown = mask(address_of(item))
    except crypto.CryptoError:
        shown = None
    return {"masked": shown, "report": item.state, "news": news_state(item)}


def subscribed(db: Session) -> list[AuditMail]:
    """Кому сейчас можно послать советы и предложения: согласие подтверждено, не отозвано, срок заявки не вышел.
    Адрес один раз, даже если его подтвердили в нескольких заявках; нечитаемый ключом пропускаем."""
    from echo_api import audit_leads  # локально: он зовет этот модуль

    rows = db.scalars(select(AuditMail).join(AuditReport, AuditReport.id == AuditMail.report_id).where(
        AuditMail.news_version.is_not(None), AuditMail.confirmed_at.is_not(None), AuditMail.stopped_at.is_(None),
        AuditReport.lead_at > now() - audit_leads.KEEP).order_by(AuditMail.confirmed_at)).all()
    found: dict[str, AuditMail] = {}
    for row in rows:
        with contextlib.suppress(crypto.CryptoError):
            found[address_of(row)] = row
    return list(found.values())


# ---------------------------------------------------------------- письмо с отчетом

def _allowed(db: Session, address: str) -> bool:
    from echo_api import audit_service  # локально: он зовет этот модуль

    to = audit_service.mail_subject(address)
    return audit_service.hit_many(db, [("to", "mail_to", to, LIMIT_TO), ("all", "mail_all", "all", LIMIT_ALL)]) is None


def send_report(mail_id: uuid.UUID, key: str, send=None) -> None:
    """Одно письмо со ссылкой на полный отчет. Вызывать после commit заявки; своя сессия, сбой заявке не мешает.
    Повтора нет: отчет человек уже видит на сайте, а исход показан сотруднику в карточке заявки."""
    state = "failed"
    try:
        with session_factory()() as db:
            item = db.get(AuditMail, mail_id)
            row = db.get(AuditReport, item.report_id) if item is not None else None
            if row is None:
                return  # заявку успели удалить
            address, news, host = address_of(item), item.news_version is not None, row.host
            if not _allowed(db, address):
                state = "limited"
            else:
                from echo_api import audit_service

                values = {"site": audit_service.display_domain(host),
                          "report": "%s/public/audit/%s/pdf?scope=full" % (get_settings().api_origin, key)}
                if news:
                    values["confirm"] = link(CONFIRM, mail_id)
                letter = mail_templates.render("audit_report_news" if news else "audit_report",
                                               get_settings().app_origin, **values)
                try:
                    (send or mail.send)(address, letter.subject, letter.text, html=letter.html)
                    state = "sent"
                except (mail.MailRejected, mail.MailDisabled, mail.MailUnreachable) as e:
                    log.warning("Письмо с отчетом диагностики не ушло: %s", type(e).__name__)
                except mail.MailError:
                    state = "unknown"
            # строку могли удалить, пока письмо уходило: обновляем, только если она на месте
            item = db.get(AuditMail, mail_id, populate_existing=True, with_for_update=True)
            if item is not None:
                item.state = state
            db.commit()
    except Exception as e:  # noqa: BLE001 - заявка уже записана, письмо вторично
        log.warning("Письмо с отчетом диагностики не подготовлено (%s)", type(e).__name__)


def send_async(mail_id: uuid.UUID, key: str) -> None:
    try:
        threading.Thread(target=send_report, args=(mail_id, key), name="echo-lead-mail", daemon=True).start()
    except RuntimeError as e:
        log.warning("Письмо с отчетом диагностики не отправлено: %s", type(e).__name__)


# ---------------------------------------------------------------- подтверждение и отписка по ссылке из письма

def _mac(raw: bytes) -> bytes:
    return hmac.new(yandex_oauth.state_key(), b"lead-mail:" + raw, hashlib.sha256).digest()[:MAC_BYTES]


def link(path: str, mail_id: uuid.UUID) -> str:
    token = base64.urlsafe_b64encode(mail_id.bytes + _mac(mail_id.bytes)).decode().rstrip("=")
    return "%s%s?t=%s" % (get_settings().api_origin, path, token)


def read(token: str) -> uuid.UUID | None:
    if len(token) != 43:
        return None
    try:
        raw = base64.b64decode(token.encode("ascii") + b"=", altchars=b"-_", validate=True)
    except (UnicodeEncodeError, binascii.Error):
        return None
    return uuid.UUID(bytes=raw[:16]) if hmac.compare_digest(raw[16:], _mac(raw[:16])) else None


BROKEN = ("Ссылка не сработала", "<p>Возможно, она скопирована не целиком или заявка уже удалена. "
          "Если остались вопросы, напишите на %s.</p>" % mail_templates.SUPPORT)
STOPPED = ("Вы отписаны", "<p>Советов и предложений Echo AI на эту почту больше не будет.</p>")
# по ссылке удаленной или замененной заявки адрес уже не узнать, а он мог подписаться из другой
ONLY_THIS = ("По этой заявке писем не будет", "<p>Если советы и предложения Echo AI все равно приходят, нажмите "
             "«Отписаться» в последнем письме или напишите на %s: отпишем вашу почту.</p>" % mail_templates.SUPPORT)
ACTIVE = "Echo AI будет присылать советы по продвижению сайта и предложения услуг. Отписаться можно в любом письме."


def _button(path: str, token: str, words: str) -> str:
    return '<form method="post" action="%s?t=%s"><button>%s</button></form>' % (path, escape(token), words)


def _item(db: Session, token: str, *, lock: bool = False) -> AuditMail | None:
    ident = read(token)
    if ident is None:
        return None
    from echo_api import audit_leads

    query = (select(AuditMail).join(AuditReport, AuditReport.id == AuditMail.report_id)
             .where(AuditMail.id == ident, AuditMail.news_version.is_not(None),
                    AuditReport.lead_at > now() - audit_leads.KEEP))
    if lock:
        query = query.with_for_update(of=AuditMail).execution_options(populate_existing=True)
    return db.scalar(query)


def _to_stop(db: Session, item: AuditMail) -> tuple[list[uuid.UUID], bool]:
    """Что выключает отписка: эту строку и подтвержденные подписки той же почты в других заявках. Человек отписывает
    почту, а не один отчет. Адреса зашифрованы, поэтому сверяем расшифровкой. False: свой адрес прочитать не вышло."""
    ids = [item.id] if news_state(item) != "off" else []
    try:
        wanted = address_of(item)
    except crypto.CryptoError:
        return ids, False
    for row in db.scalars(select(AuditMail).where(
            AuditMail.confirmed_at.is_not(None), AuditMail.stopped_at.is_(None), AuditMail.id != item.id)):
        with contextlib.suppress(crypto.CryptoError):
            if address_of(row) == wanted:
                ids.append(row.id)
    return ids, True


def _stop(db: Session, ids: list[uuid.UUID]) -> list[uuid.UUID]:
    """Выключить согласия, вернуть номера заявок, где это изменило дело. Запись в журнал и commit за вызывающим."""
    # блокировка в порядке id: две отписки одной почты не ждут друг друга
    rows = db.scalars(select(AuditMail).where(AuditMail.id.in_(ids)).order_by(AuditMail.id).with_for_update()
                      .execution_options(populate_existing=True)).all()
    changed = [row for row in rows if news_state(row) != "off"]
    for row in changed:
        row.stopped_at = func.now()
    return [row.report_id for row in changed]


def stop_by_staff(db: Session, actor: AppUser, value: str) -> dict:
    """Человек отказался от советов и предложений письмом на info@: выключить согласия этой почты во всех заявках,
    в том числе еще не подтвержденные. Заявки остаются. unreadable: сколько адресов не расшифровалось. В журнале одна
    запись без номеров заявок, как у удаления по контакту: среди них могут быть заявки скрытого проекта."""
    from echo_api.audit_leads import LeadError  # локально: он зовет этот модуль

    wanted = normalize_email(value)
    if wanted is None:
        raise LeadError("bad_contact", 422)
    ids, unreadable = [], 0
    for row in db.scalars(select(AuditMail).where(AuditMail.news_version.is_not(None), AuditMail.stopped_at.is_(None))):
        try:
            if address_of(row) == wanted:
                ids.append(row.id)
        except crypto.KeyUnavailable:
            raise LeadError("key_unavailable", 503) from None
        except crypto.CryptoError:
            unreadable += 1
    stopped = len(_stop(db, ids))
    access.audit(db, actor, "audit_mail.stop_by_staff", "", count=stopped, unreadable=unreadable)
    db.commit()
    return {"stopped": stopped, "unreadable": unreadable}


@router.get(CONFIRM)
def confirm_page(t: str = "", db: Session = Depends(get_db)) -> HTMLResponse:
    item = _item(db, t)
    if item is None:
        return page(*BROKEN, 404)
    if news_state(item) == "on":
        return page("Вы подписаны", "<p>%s</p>%s" % (ACTIVE, _button(STOP, t, "Отписаться")))
    return page("Получать письма Echo AI?", "<p>%s</p>%s" % (ACTIVE, _button(CONFIRM, t, "Подтвердить")))


@router.post(CONFIRM)
def confirm(t: str = "", db: Session = Depends(get_db)) -> HTMLResponse:
    item = _item(db, t, lock=True)
    if item is None:
        return page(*BROKEN, 404)
    if news_state(item) != "on":
        item.confirmed_at, item.stopped_at = now(), None
        access.audit(db, None, "audit_mail.confirm", item.report_id, version=item.news_version)
        db.commit()
    return page("Вы подписаны", "<p>%s</p>" % ACTIVE)


@router.get(STOP)
def stop_page(t: str = "", db: Session = Depends(get_db)) -> HTMLResponse:
    if read(t) is None:
        return page(*BROKEN, 404)
    item = _item(db, t)
    if item is None:
        return page(*ONLY_THIS)
    ids, whole = _to_stop(db, item)
    if not ids:
        return page(*(STOPPED if whole else ONLY_THIS))
    return page("Отписаться от писем?", "<p>Советы и предложения Echo AI на эту почту приходить перестанут.</p>%s"
                % _button(STOP, t, "Отписаться"))


@router.post(STOP)
def stop(t: str = "", db: Session = Depends(get_db)) -> HTMLResponse:
    """И кнопка страницы, и почтовая служба по List-Unsubscribe-Post. Повтор безвреден."""
    if read(t) is None:
        return page(*BROKEN, 404)
    item = _item(db, t)
    if item is None:
        return page(*ONLY_THIS)
    ids, whole = _to_stop(db, item)
    for report_id in _stop(db, ids):
        access.audit(db, None, "audit_mail.stop", report_id, via="letter")
    db.commit()
    return page(*(STOPPED if whole else ONLY_THIS))
