"""Коды из письма для входа по почте и для привязки почты к аккаунту (решение 50). Пароля нет.

Инварианты (тесты app/tests/test_email_login.py):
- в базе нет ни кода, ни cookie потока: только sha256 cookie и HMAC кода (ключ OAUTH_STATE_KEY, с id строки);
- код вводится в том же браузере, где запрошен (cookie потока), действует 15 минут, один раз, не больше 5 попыток;
- лимиты частоты считаются по строкам этой таблицы под блокировкой адреса и IP: на пару (адрес, IP) раз в минуту,
  3 за 15 минут, 10 в сутки (бюджет человека); на адрес от всех IP 30 кодов в сутки; на IP (IPv6 по сети /64)
  20 в час и 60 в сутки; на всю службу 300 отправленных писем с кодом входа в сутки (квота Postbox; запросы на
  адреса без допуска, которым письмо не уходит, в него не идут, но ответ при достижении один для всех);
- у привязки почты свои пределы: 5 кодов в час и 10 в сутки на аккаунт, 50 писем в сутки на службу. Письма и неверные
  попытки привязки не расходуют пределы службы для входа, и наоборот; пределы адреса и IP у них общие. При слиянии
  аккаунтов счет переходит к оставшемуся (auth_service._move_code_counts);
- потолок подбора: после 20 неверных попыток на адрес за сутки по всем кодам входа и привязки ввод отвечает
  rate_limited до выхода старых попыток из окна; первая попытка каждого кода идет без потолка (свежий код человека
  работает), так что бюджет подбора не больше 20 + 30 = 50 в сутки (шанс 5 из 100 000). Новый код не гасит
  прежние: чужой запрос не должен ломать код человека;
- общий потолок подбора на службу: после 100 неверных попыток входа за сутки по кодам, ушедшим письмом, у каждого кода
  остается одна попытка (та же первая), пока старые не выйдут из окна. Вход при этом не закрывается никому: свежий код
  с первого раза работает. Подбор по многим адресам сразу: не больше 100 + 300 = 400 попыток в сутки вместо 1500.
  У привязки так же после 50 неверных попыток: не больше 50 + 50 = 100 в сутки;
- браузер, где уже был вход по этому адресу (cookie доверия, HMAC адреса), не упирается в потолки адреса и службы:
  злоумышленник с нескольких IP не отключает человеку вход по почте; лимиты пары и IP для него те же;
- ответ на запрос кода не зависит от того, есть ли аккаунт с этим адресом (решает вызывающий код, а письмо уходит
  после ответа).
"""
import hashlib
import hmac
import ipaddress
import logging
import secrets
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.orm import Session

from echo_api import mail
from echo_api import yandex_oauth as y
from echo_api.config import Settings
from echo_api.db_locks import person_first
from echo_api.models import EmailChallenge, now

CODE_TTL = timedelta(minutes=15)
RESEND_AFTER = timedelta(seconds=60)
MAX_ATTEMPTS = 5
KEEP_ROWS = timedelta(days=1)
# (окно, предел) по адресу и по IP; пределы на IP шире: за одним IP бывает офис или мобильный оператор
PAIR_LIMITS = ((timedelta(minutes=15), 3), (timedelta(days=1), 10))
EMAIL_DAY_LIMIT = (timedelta(days=1), 30)
EMAIL_FAILS_PER_DAY = 20
SERVICE_FAILS_PER_DAY = 100
LINK_SERVICE_FAILS_PER_DAY = 50
IP_LIMITS = ((timedelta(hours=1), 20), (timedelta(days=1), 60))
SERVICE_DAY_LIMIT = (timedelta(days=1), 300)
LINK_SERVICE_DAY_LIMIT = (timedelta(days=1), 50)
LINK_USER_LIMITS = ((timedelta(hours=1), 5), (timedelta(days=1), 10))
CODE_DIGITS = 6

log = logging.getLogger("echo_api.email_auth")


class RateLimited(RuntimeError):
    def __init__(self, retry_after: int):
        super().__init__("rate_limited")
        self.retry_after = max(1, int(retry_after))


class CodeError(RuntimeError):
    """code: bad_code (attempts_left > 0) или code_expired (нужно запросить новый код)."""

    def __init__(self, code: str, attempts_left: int = 0):
        super().__init__(code)
        self.code, self.attempts_left = code, attempts_left


@dataclass(frozen=True)
class Started:
    flow: str  # значение cookie потока
    code: str  # уходит только в письмо


def normalize_email(value) -> str | None:
    """Адрес в нижнем регистре или None. Точки и плюс в имени не трогаем: это разные ящики у разных почт."""
    if not isinstance(value, str):
        return None
    email = value.strip().lower()
    return email if mail.valid_address(email) else None


def _sha(raw: str) -> bytes:
    return hashlib.sha256(raw.encode()).digest()


def _key() -> bytes:
    """Ключ OAUTH_STATE_KEY: без него код из 6 цифр по утекшей базе подбирался бы перебором за секунды. Без ключа вход
    по почте выключен (email_enabled ниже), сюда не доходит."""
    return y.state_key()


def has_key() -> bool:
    try:
        _key()
    except y.OAuthError:
        return False
    return True


def _code_hash(challenge_id, code: str) -> bytes:
    return hmac.new(_key(), ("code:%s:%s" % (challenge_id, code)).encode(), hashlib.sha256).digest()


def _ip_bucket(ip: str | None) -> str:
    """IPv6 считается по сети /64: у одного абонента их сколько угодно адресов внутри сети."""
    try:
        addr = ipaddress.ip_address((ip or "").split("%", 1)[0])  # без scope id (fe80::1%eth0)
        if addr.version == 6:
            if addr.ipv4_mapped is not None:
                return str(addr.ipv4_mapped)
            return str(ipaddress.ip_network((addr, 64), strict=False))
        return str(addr)
    except ValueError:
        return ip or "-"


def ip_hash(ip: str | None) -> bytes:
    """IP в базе не храним: HMAC, 16 байт, только для лимитов."""
    return hmac.new(_key(), ("ip:%s" % _ip_bucket(ip)).encode(), hashlib.sha256).digest()[:16]


TRUST_TTL = timedelta(days=180)


def _trust_mac(email: str, issued: int) -> str:
    return hmac.new(_key(), ("trust:%s:%d" % (email, issued)).encode(), hashlib.sha256).hexdigest()


def trust_token(email: str, issued: int | None = None) -> str:
    """Cookie доверия браузеру после входа по адресу: снимает потолки адреса и службы, входа не дает. Дата выдачи
    внутри подписи: старше TRUST_TTL не принимается."""
    issued = int(now().timestamp()) if issued is None else issued
    return "%d.%s" % (issued, _trust_mac(email, issued))


def trusted(email: str, token: str | None) -> bool:
    return trust_issued(email, token) is not None


def trust_issued(email: str, token: str | None) -> int | None:
    """Время выдачи действующей cookie доверия этого адреса (секунды эпохи) или None. Вход паролем сравнивает его со
    временем смены пароля: cookie, выданная до смены, предел адреса не снимает (решение 900)."""
    if not isinstance(token, str) or token.count(".") != 1:
        return None
    issued, mac = token.split(".")
    if not issued.isascii() or not issued.isdigit() or len(issued) > 12:
        return None
    age = now().timestamp() - int(issued)
    if not (-300 < age < TRUST_TTL.total_seconds()):
        return None
    if not hmac.compare_digest(mac.encode(), _trust_mac(email, int(issued)).encode()):
        return None
    return int(issued)


def _fails_wait(db: Session, where: tuple, limit: int, current) -> int | None:
    """Потолок неверных попыток за сутки по кодам входа и привязки, подходящим под where (адрес или вся служба).
    Удачная попытка гасит код и в счет не идет. None: потолок не достигнут; иначе секунды, когда старые неверные
    попытки выйдут из окна суток."""
    rows = db.execute(
        select(EmailChallenge.created_at, EmailChallenge.attempts, EmailChallenge.used_at)
        .where(*where, EmailChallenge.attempts > 0, EmailChallenge.created_at > current - timedelta(days=1))
        .order_by(EmailChallenge.created_at)
    ).all()
    fails = [(at, n - (1 if used is not None else 0)) for at, n, used in rows]
    total = sum(n for _, n in fails)
    if total < limit:
        return None
    for at, n in fails:  # от старых к новым: когда выйдет из окна столько, что останется меньше потолка
        total -= n
        if total < limit:
            return int((at + timedelta(days=1) - current).total_seconds()) + 1
    return 86400


def _lock(db: Session, email: str, iph: bytes, user_id=None):
    """Запросы по одному адресу, с одного IP и из одного аккаунта идут по очереди: иначе параллельные запросы прошли бы
    лимит. Порядок блокировок всегда адрес, IP, аккаунт, служба: взаимной блокировки нет."""
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": "email_challenge:" + email})
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": "email_challenge_ip:" + iph.hex()})
    if user_id is not None:
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": "email_challenge_user:%s" % user_id})


def _retry_after(db: Session, where, limits, current) -> int | None:
    """Секунды до освобождения места: limit-я с конца строка окна выходит из окна. None: лимит не достигнут."""
    for window, limit in limits:
        oldest = db.scalar(
            select(EmailChallenge.created_at)
            .where(*where, EmailChallenge.created_at > current - window)
            .order_by(EmailChallenge.created_at.desc())
            .offset(limit - 1)
            .limit(1)
        )
        if oldest is not None:
            return int((oldest + window - current).total_seconds()) + 1
    return None


def start(db: Session, purpose: str, email: str, ip: str | None, consent_version=None, user_id=None,
          trust: str | None = None, mailed: bool = True) -> Started:
    """Создать код. Лимиты в описании модуля; trust: cookie доверия этого браузера; mailed: письмо уйдет (адрес
    допущен). Потолок службы проверяется для любого адреса (ответ не выдает допуск), а считает только письма."""
    current = now()
    iph = ip_hash(ip)
    _lock(db, email, iph, user_id)
    if user_id is not None:
        person_first(db, user_id)  # раньше строк кодов: слияние аккаунтов держит человека и ждет их
    db.execute(delete(EmailChallenge).where(EmailChallenge.created_at < current - KEEP_ROWS))
    pair = (EmailChallenge.email == email, EmailChallenge.ip_hash == iph)
    last = db.scalar(select(func.max(EmailChallenge.created_at)).where(*pair))
    if last is not None and last + RESEND_AFTER > current:
        db.commit()
        raise RateLimited((last + RESEND_AFTER - current).total_seconds() + 1)
    is_trusted = trusted(email, trust)
    wait = _retry_after(db, pair, PAIR_LIMITS, current)
    if wait is None and user_id is not None:
        wait = _retry_after(db, (EmailChallenge.user_id == user_id,), LINK_USER_LIMITS, current)
    if wait is None and not is_trusted:
        wait = _retry_after(db, (EmailChallenge.email == email,), (EMAIL_DAY_LIMIT,), current)
        if wait is not None:
            log.warning("Потолок кодов на адрес за сутки (возможен подбор): адрес %s", ip_hash(email).hex()[:8])
    if wait is None:
        wait = _retry_after(db, (EmailChallenge.ip_hash == iph,), IP_LIMITS, current)
    if wait is None and not is_trusted:
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext('email_challenge_service'))"))
        limit = LINK_SERVICE_DAY_LIMIT if purpose == "link" else SERVICE_DAY_LIMIT
        wait = _retry_after(db, _service_rows(purpose), (limit,), current)
        if wait is not None:
            log.error("Потолок кодов службы за сутки: письма с кодами не уходят (%s)", purpose)
    if wait is not None:
        db.commit()
        raise RateLimited(wait)
    flow = secrets.token_urlsafe(32)
    code = "".join(secrets.choice("0123456789") for _ in range(CODE_DIGITS))
    row = EmailChallenge(
        purpose=purpose,
        email=email,
        user_id=user_id,
        flow_hash=_sha(flow),
        code_hash=b"\0" * 32,
        consent_version=consent_version,
        ip_hash=iph,
        mailed=mailed,
        created_at=current,
        expires_at=current + CODE_TTL,
    )
    db.add(row)
    db.flush()
    row.code_hash = _code_hash(row.id, code)
    db.commit()
    return Started(flow, code)


def _service_rows(purpose: str) -> tuple:
    """Строки для пределов службы: у входа и привязки они раздельные. Коды без письма (адрес без допуска) в счет не
    идут: войти по ним нельзя, а чужими адресами предел выбрали бы за всех."""
    return EmailChallenge.mailed.is_(True), EmailChallenge.purpose == purpose


def _service_spent(db: Session, purpose: str, current) -> bool:
    """Общий предел неверных кодов этого назначения за сутки выбран."""
    limit = LINK_SERVICE_FAILS_PER_DAY if purpose == "link" else SERVICE_FAILS_PER_DAY
    return _fails_wait(db, _service_rows(purpose), limit, current) is not None


def verify(db: Session, purpose: str, flow: str | None, code, user_id=None, trust: str | None = None,
           hold=None) -> EmailChallenge:
    """Проверить код. Возвращает погашенную строку (used_at задан и записан) или бросает CodeError либо RateLimited
    (потолок неверных попыток на адрес за сутки; браузер с cookie доверия этого адреса в него не упирается).

    Попытка списывается до сравнения одним условным UPDATE: параллельные запросы не получают лишних попыток.
    Гашение тоже условное: один код дает один вход, даже если два запроса с верным кодом пришли одновременно.
    Потолок неверных попыток считается под блокировкой адреса до списания попытки.
    hold(адрес) истинно: код верный, но человеку надо сначала ответить (offer_required). Код не гасим, а попытку
    возвращаем: иначе тот же код после ответа упирался бы в потолок адреса или в предел попыток без ошибки человека.
    """
    if not flow:
        raise CodeError("code_expired")
    row = db.scalar(select(EmailChallenge).where(EmailChallenge.flow_hash == _sha(flow)))
    if row is None or row.purpose != purpose or row.user_id != user_id:
        raise CodeError("code_expired")
    current = now()
    if not trusted(row.email, trust):
        # первая попытка каждого кода идет без потолка: иначе чужие неверные попытки отключали бы человеку вход
        # свежим кодом на сутки; бюджет подбора на адрес 20 + число кодов (не больше 30) в сутки. Число попыток
        # перечитывается под блокировкой адреса: параллельные «первые» попытки идут по очереди
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": "email_challenge:" + row.email})
        spent = db.scalar(select(EmailChallenge.attempts).where(EmailChallenge.id == row.id))
        if spent:
            wait = _fails_wait(db, (EmailChallenge.email == row.email,), EMAIL_FAILS_PER_DAY, current)
            if wait is not None:
                db.commit()
                log.warning("Потолок неверных кодов на адрес за сутки: адрес %s", ip_hash(row.email).hex()[:8])
                raise RateLimited(wait)
            # после блокировки адреса, как в start: порядок блокировок один
            db.execute(text("SELECT pg_advisory_xact_lock(hashtext('email_challenge_service'))"))
            if _service_spent(db, purpose, current):
                db.commit()
                log.error("Общий потолок неверных кодов службы за сутки (возможен подбор): у кода одна попытка")
                raise CodeError("code_expired")
    attempts = db.scalar(
        update(EmailChallenge)
        .where(
            EmailChallenge.id == row.id,
            EmailChallenge.used_at.is_(None),
            EmailChallenge.expires_at > current,
            EmailChallenge.attempts < MAX_ATTEMPTS,
        )
        .values(attempts=EmailChallenge.attempts + 1)
        .returning(EmailChallenge.attempts)
    )
    db.commit()
    if attempts is None:
        raise CodeError("code_expired")
    ok = (
        isinstance(code, str)
        and len(code) == CODE_DIGITS
        and code.isascii()
        and code.isdigit()
        and hmac.compare_digest(_code_hash(row.id, code), row.code_hash)
    )
    if not ok:
        left = MAX_ATTEMPTS - attempts
        # общий предел выбран: вторая попытка не проверяется, поэтому и не обещаем ее
        if left > 0 and not trusted(row.email, trust) and _service_spent(db, purpose, current):
            left = 0
        raise CodeError("bad_code" if left > 0 else "code_expired", left)
    if hold is not None and hold(row.email):
        db.execute(update(EmailChallenge).where(EmailChallenge.id == row.id)
                   .values(attempts=EmailChallenge.attempts - 1))
        db.commit()
        raise CodeError("offer_required")
    used = db.execute(
        update(EmailChallenge)
        .where(EmailChallenge.id == row.id, EmailChallenge.used_at.is_(None))
        .values(used_at=current)
    ).rowcount
    db.commit()
    if used != 1:
        raise CodeError("code_expired")
    db.refresh(row)
    return row


def get_mailer():
    """Отправщик писем: в тестах подменяется."""
    return mail.send


def email_enabled(settings: Settings) -> bool:
    if not settings.email_login or not has_key():
        return False  # без OAUTH_STATE_KEY хеш кода нечем защитить от перебора по утекшей базе
    try:
        mail.MailConfig.from_env()
    except mail.MailDisabled:
        return False
    return True


def send_notice(sender, template: str, email: str, app_origin: str, **values):
    """Уведомление без кода (способы входа, пароль, доступ к репозиторию); values: слова для шаблона. Адрес в журнал
    не пишется."""
    from echo_api import mail_templates

    letter = mail_templates.render(template, app_origin, **values)
    try:
        sender(email, letter.subject, letter.text, html=letter.html)
    except mail.MailError as e:
        log.error("Уведомление не отправлено: %s", e)


def send_code(sender, template: str, email: str, code: str, app_origin: str):
    """Отправка после ответа клиенту (фоновая задача): время ответа не выдает, есть ли аккаунт. Адрес в журнал не
    пишется."""
    from echo_api import mail_templates

    letter = mail_templates.render(template, app_origin, code=code)
    try:
        sender(email, letter.subject, letter.text, html=letter.html)
    except mail.MailError as e:
        log.error("Код входа не отправлен: %s", e)
