"""Отписка от писем по ссылке из письма, без входа в кабинет (RFC 8058).

Ссылка ведет на одного человека и один проект, подписана ключом OAUTH_STATE_KEY и не истекает: письмо открывают и через
месяц. Она умеет только выключать: обе отметки «Писем на почту» этого проекта. Включить снова можно лишь в кабинете.
Открытие ссылки (GET) ничего не меняет: почтовые службы открывают ссылки из писем сами, ради проверки. Отписывает POST:
кнопка страницы или сама почтовая служба по заголовку List-Unsubscribe-Post. Повтор безвреден.
Кто и когда отписался, видно в журнале клиента: `notify.mail` с `via=letter`.
"""
import base64
import binascii
import hashlib
import hmac
import uuid
from html import escape

from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import yandex_oauth
from echo_api.config import get_settings
from echo_api.database import get_db
from echo_api.db_locks import client_first, person_first
from echo_api.models import Client, Membership, now
from echo_api.publishing.content import audit

PATH = "/mail/unsubscribe"
MAC_BYTES = 16
router = APIRouter()


def _mac(pair: bytes) -> bytes:
    return hmac.new(yandex_oauth.state_key(), b"mail-unsubscribe:" + pair, hashlib.sha256).digest()[:MAC_BYTES]


def link(user_id: uuid.UUID, client_id: uuid.UUID) -> str:
    pair = user_id.bytes + client_id.bytes
    return "%s%s?t=%s" % (get_settings().api_origin, PATH, base64.urlsafe_b64encode(pair + _mac(pair)).decode())


def read(token: str) -> tuple[uuid.UUID, uuid.UUID] | None:
    """Человек и проект из ссылки или None: ссылка испорчена, подделана или подписана прежним ключом."""
    if len(token) != 64:
        return None
    try:
        raw = base64.b64decode(token.encode("ascii"), altchars=b"-_", validate=True)
    except (UnicodeEncodeError, binascii.Error):
        return None
    pair, mac = raw[:32], raw[32:]
    if not hmac.compare_digest(mac, _mac(pair)):
        return None
    return uuid.UUID(bytes=pair[:16]), uuid.UUID(bytes=pair[16:])


def _subscribed(member: Membership) -> bool:
    return member.mail_notify is True or member.mail_reports is True


def turn_off(db: Session, user_id: uuid.UUID, client_id: uuid.UUID) -> None:
    """Выключить обе отметки. Уже выключены или человека в проекте больше нет: ничего не пишем."""
    person_first(db, user_id)  # порядок блокировок как у отметки в кабинете (notify_routes.mail_change)
    client_first(db, client_id)
    member = db.execute(select(Membership).where(
        Membership.user_id == user_id, Membership.client_id == client_id).with_for_update()).scalar_one_or_none()
    if member is not None and _subscribed(member):
        changed = {}
        if member.mail_notify is True:
            member.mail_notify = changed["on"] = False
        if member.mail_reports is True:
            member.mail_reports = changed["reports_on"] = False
        audit(db, client_id, "notify.mail", role="client", user_id=user_id, now=now(), via="letter", **changed)
    db.commit()


STYLE = """
body { margin: 0; background: #f5f5f7; color: #1d1d1f; font: 16px/1.5 system-ui, sans-serif }
main { max-width: 480px; margin: 0 auto; padding: 32px 16px }
.brand { font-weight: 700 }
.card { background: #fff; border: 1px solid #e5e5ea; border-radius: 14px; padding: 24px; margin: 16px 0;
  overflow-wrap: anywhere }
h1 { font-size: 22px; line-height: 1.3; margin: 0 0 12px }
p { margin: 0 0 16px }
p:last-child, form { margin: 0 }
button { font: inherit; font-weight: 600; min-height: 48px; padding: 0 24px; border: 0; border-radius: 10px;
  background: #2146e0; color: #fff; cursor: pointer }
a { color: #2146e0 }
"""
STILL = "Коды для входа и письма о безопасности аккаунта приходить продолжат."


def _page(title: str, body: str, status: int = 200) -> HTMLResponse:
    style = base64.b64encode(hashlib.sha256(STYLE.encode()).digest()).decode()
    return HTMLResponse(
        '<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" '
        'content="width=device-width, initial-scale=1"><meta name="robots" content="noindex">'
        '<title>%s · Echo AI</title>'
        '<style>%s</style></head><body><main><div class="brand">Echo AI</div><div class="card"><h1>%s</h1>%s</div>'
        '</main></body></html>' % (title, STYLE, title, body), status_code=status, headers={
            "Content-Security-Policy": "default-src 'none'; style-src 'sha256-%s'; base-uri 'none'; "
                                       "frame-ancestors 'none'; form-action 'self'" % style,
            "Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff"})


def _settings_link(words: str) -> str:
    return '<a href="%s/notifications">%s</a>' % (escape(get_settings().app_origin), words)


def _broken() -> HTMLResponse:
    return _page("Ссылка не сработала", "<p>Возможно, она скопирована не целиком. Отключить письма можно в кабинете: "
                 "%s.</p>" % _settings_link("«Уведомления»"), 404)


def _done() -> HTMLResponse:
    return _page("Вы отписаны", "<p>Писем об этом проекте больше не будет. %s</p><p>Включить снова: %s.</p>"
                 % (STILL, _settings_link("«Уведомления» в кабинете")))


@router.get(PATH)
def ask(t: str = "", db: Session = Depends(get_db)):
    pair = read(t)
    if pair is None:
        return _broken()
    member, client = db.get(Membership, pair), db.get(Client, pair[1])
    if member is None or client is None or not _subscribed(member):
        return _done()
    return _page(
        "Отписаться от писем?",
        "<p>Проект «%s». Мы перестанем писать на почту, что нужно ваше действие или готов отчет. "
        "Оставить что-то одно можно в кабинете: %s.</p><p>%s</p>"
        '<form method="post" action="%s?t=%s"><button>Отписаться</button></form>'
        % (escape(client.name), _settings_link("«Уведомления»"), STILL, PATH, t))


@router.post(PATH)
def unsubscribe(t: str = "", db: Session = Depends(get_db)):
    pair = read(t)
    if pair is None:
        return _broken()
    turn_off(db, *pair)
    return _done()
