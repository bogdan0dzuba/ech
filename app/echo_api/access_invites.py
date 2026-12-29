"""Ссылка на подключение аналитики одного сайта (решение 1241). Вызывающий управляет транзакцией.

Почту получателя не спрашиваем и у сервисов не запрашиваем: право дает сама ссылка (секрет 256 бит, срок, отзыв), а
подключить по ней можно только ресурсы домена, на который она выписана. В базе только хеши секретов.

Порядок блокировок во всех функциях один: строка клиента, затем приглашение и шаги. Маршруты, которые пишут строки со
ссылкой на сотрудника (выпуск, отзыв, возврат), до этого блокируют его строку (`access_routes`), как `put_site`: внешний
ключ тоже ждет эту строку, иначе ожидание было бы встречным.
"""
import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import sqlalchemy as sa

from echo_api import domain_names
from echo_api.models import Base, Client, Connection, RepoAccess, Site

_inv = Base.metadata.tables["access_invite"]
_step = Base.metadata.tables["access_invite_provider"]
PROVIDERS = ("yandex", "google")
STATUSES = ("pending", "connected", "skipped", "failed", "waiting", "missing")
# Почему шаг не удался: закрытый набор, слова для человека на странице клиента и в кабинете
REASONS = ("denied", "scopes", "other_account", "unavailable", "too_many", "saved", "unproven", "unproven_kept",
           "disconnected")
TTL = MAX_TTL = 7 * 86400
STATE_TTL = 600
ANY = object()  # действие без сверки ссылки
STATE_PREFIX = "access_"
COUNTER_MARK = ".counter"  # конец state, с которым у Яндекса попросили и право на счетчик; точки в случайной части нет


def _now():
    return datetime.now(UTC)


def _hash(value):
    return hashlib.sha256(value.encode("utf-8")).digest()


def domain_of(value):
    """Имя хоста в punycode и нижнем регистре. Адрес сайта и домен из запроса сравниваются в одном виде."""
    host = urlsplit(value if "://" in value else "//" + value).hostname
    if not host:
        raise ValueError("Некорректный домен")
    return host.rstrip(".").encode("idna").decode("ascii").lower()


def readable(host):
    """Имя хоста буквами: «xn--…» владелец сайта за свой адрес не примет. Только для показа."""
    try:
        return domain_names.display_domain(host)
    except ValueError:
        return host


def _site_domain(db, client_id):
    value = db.scalar(sa.select(Site.url).where(Site.client_id == client_id))
    return domain_of(value) if value else None


def _provider(provider):
    if provider not in PROVIDERS:
        raise ValueError("Неизвестный провайдер")


def _active(row):
    return row is not None and row.revoked_at is None and row.expires_at > _now()


def lock_client(db, client_id):
    # key_share: вставки с внешним ключом на клиента (журнал) не ждут, иначе webhook, который держит tg_channel и пишет
    # журнал, и подключение канала по ссылке ждали бы друг друга
    return db.scalar(sa.select(Client.id).where(Client.id == client_id).with_for_update(key_share=True))


class Changed(Exception):
    """Действующая ссылка уже не та, которую человек видел на экране."""


def _same(previous, seen):
    """seen: номер ссылки с экрана, None если действующей не было, ANY если экран номера не прислал. Кончившуюся ссылку
    действие никому не ломает, поэтому сверяем только действующую."""
    if seen is not ANY and previous is not None and previous["active"] and str(previous["id"]) != str(seen):
        raise Changed


def issue(db, client_id, domain, actor_id, ttl=TTL, ask=(), seen=ANY):
    """Отозвать прежнюю ссылку и выдать новую. Возвращает id и секрет: секрет показывается один раз. ask: сервисы, где
    доступ есть, но от клиента ждем разрешения добавить недостающее: шаг остается открытым. seen: `_same`."""
    if actor_id is None:
        raise ValueError("Не указан автор приглашения")
    if not 1 <= ttl <= MAX_TTL:
        raise ValueError("Некорректный срок приглашения")
    # Блокировка клиента сериализует выпуск, в том числе когда приглашений еще нет.
    if lock_client(db, client_id) is None:
        raise ValueError("Клиент не найден")
    if _site_domain(db, client_id) != domain_of(domain):
        raise ValueError("Домен сайта изменился")
    previous = statuses(db, client_id)
    _same(previous, seen)
    _revoke(db, client_id)
    ident, raw, at = uuid.uuid4(), secrets.token_urlsafe(32), _now()
    db.execute(_inv.insert().values(id=ident, client_id=client_id, domain=domain_of(domain), secret_hash=_hash(raw),
                                    created_by=actor_id, created_at=at, expires_at=at + timedelta(seconds=ttl)))
    # о том, что уже работает, клиента не просим: повторный вход ничего не дает, а «только чтение» снял бы разрешение
    # создавать недостающее, данное раньше (#1206)
    alive = set(db.scalars(sa.select(Connection.provider).where(
        Connection.client_id == client_id, Connection.provider.in_(PROVIDERS), Connection.status == "active")))
    # предупреждение сотруднику не теряется; берем сохраненную причину: у брошенного входа `_steps` отдает «expired»
    doubt = set(db.scalars(sa.select(_step.c.provider).where(
        _step.c.invite_id == previous["id"], _step.c.reason.in_(_DOUBT)))) if previous else set()
    db.execute(_step.insert(), [
        {"invite_id": ident, "client_id": client_id, "provider": p, "create_allowed": False,
         "status": "connected" if p in alive and p not in ask else "pending",
         "reason": "unproven" if p in alive & doubt else None} for p in PROVIDERS])
    return ident, raw


def _revoke(db, client_id):
    return db.execute(_inv.update().where(_inv.c.client_id == client_id, _inv.c.revoked_at.is_(None))
                      .values(revoked_at=_now())).rowcount


def revoke(db, client_id, seen=ANY):
    """Отозвать ссылки клиента. Уже подключенные сервисы остаются. seen: `_same`."""
    lock_client(db, client_id)
    _same(statuses(db, client_id), seen)
    return _revoke(db, client_id)


def _find(db, raw):
    if not isinstance(raw, str) or not raw or len(raw) > 256:
        return None
    return db.execute(sa.select(_inv).where(_inv.c.secret_hash == _hash(raw))).one_or_none()


def _locked(db, invite_id, client_id):
    """Действующее приглашение под блокировкой клиента и строки приглашения, иначе None."""
    lock_client(db, client_id)
    row = db.execute(sa.select(_inv).where(_inv.c.id == invite_id).with_for_update()).one_or_none()
    return row if _active(row) and _site_domain(db, row.client_id) == row.domain else None


def login_expired(status, state_expires_at):
    """Вход начат, но за отведенное время не завершен. Сама ссылка при этом действует."""
    return status == "waiting" and state_expires_at is not None and state_expires_at <= _now()


def _steps(db, invite_id):
    return {r.provider: {"status": r.status,
                         "reason": "expired" if login_expired(r.status, r.state_expires_at) else r.reason}
            for r in db.execute(sa.select(_step.c.provider, _step.c.status, _step.c.reason, _step.c.state_expires_at)
                                .where(_step.c.invite_id == invite_id))}


def _repo(row):
    """Последняя попытка шага GitHub (`access_github`): {status, reason, at} или None. Вход или выбор репозитория, не
    законченный за отведенное время, это waiting с причиной expired, как у Яндекса и Google."""
    if row.repo_status is None:
        return None
    if row.repo_status in ("waiting", "choosing") and row.repo_at + timedelta(seconds=STATE_TTL) <= _now():
        return {"status": "waiting", "reason": "expired", "at": row.repo_at}
    return {"status": row.repo_status, "reason": row.repo_reason, "at": row.repo_at}


def note_repo(db, invite_id, status, reason=None, *, attempt=None, start=False):
    """Записать, чем кончилась попытка шага GitHub. start: попытка attempt начата, дальше принимаются только ее итоги:
    поздний ответ прежней вкладки новую не портит. Итог попытки, начатой до сохраненного доступа, не пишется (второй
    браузер отказал или отправил заявку, когда первый уже подключил): иначе он закрыл бы собой потерю этого доступа.
    attempt None: решение человека на странице (пропуск). Без commit."""
    where = [_inv.c.id == invite_id]
    access = sa.select(RepoAccess.id).where(RepoAccess.client_id == _inv.c.client_id)
    if start:
        where.append(~access.where(RepoAccess.status == "active").exists())  # подключили, пока эта попытка начиналась
    elif attempt is not None:
        where += [_inv.c.repo_attempt == attempt, ~access.where(RepoAccess.consented_at >= _inv.c.repo_at).exists()]
    db.execute(_inv.update().where(*where).values(
        repo_status=status, repo_reason=reason, repo_at=_now(), **({"repo_attempt": attempt} if start else {})))


def lookup(db, raw_secret):
    return _opened(db, _find(db, raw_secret))


def lookup_id(db, invite_id):
    """То же по номеру приглашения из подписанного state (`access_site`)."""
    try:
        ident = uuid.UUID(str(invite_id))
    except ValueError:
        return None
    return _opened(db, db.execute(sa.select(_inv).where(_inv.c.id == ident)).one_or_none())


def _opened(db, row):
    if not _active(row) or _site_domain(db, row.client_id) != row.domain:
        return None
    return {"id": row.id, "client_id": row.client_id, "domain": row.domain, "expires_at": row.expires_at,
            "created_by": row.created_by, "created_at": row.created_at,
            "steps": _steps(db, row.id), "repo": _repo(row)}


def _open_step(again):
    """Какой шаг можно менять: неподключенный, а при `again` и подключенный (доступ потерян или клиент добавляет
    недостающее право, решает маршрут)."""
    return sa.true() if again else _step.c.status != "connected"


_DOUBT = ("unproven", "unproven_kept")


def _keep_doubt(reason):
    """«Аккаунт с сайтом не связан» относится к подключенному доступу: отказ при дозапросе его не снимает.
    unproven_kept: к тому же последний дозапрос не удался, клиенту об этом говорит страница."""
    return sa.case((_step.c.reason.in_(_DOUBT), "unproven" if reason is None else "unproven_kept"),
                   else_=sa.cast(reason, _step.c.reason.type))


def restart(db, invite_id):
    """Отсчитать ссылку заново: доступ, отключенный раньше этого момента, по ней можно дать снова."""
    db.execute(_inv.update().where(_inv.c.id == invite_id).values(created_at=_now()))


def begin(db, raw_secret, provider, browser_secret, create_allowed=False, counter=False, again=False, live=False):
    """Создать одноразовый state для браузера. Новый старт заменяет предыдущий. create_allowed: человек разрешил
    создать в своем аккаунте недостающее для этого сайта (текст согласия на странице, `access_page`). counter: просим
    право на счетчик. Отметка внутри state: в базе хеш всей строки, подменить отметку нельзя. again: `_open_step`.
    live: дозапрос прав у работающего доступа, шаг остается подключенным и клиента не держит. Срок входа сроком
    ссылки не обрезаем: по нему входы различают (`_attempt`), а кончившуюся ссылку не примет `_locked`."""
    _provider(provider)
    if not isinstance(browser_secret, str) or not 1 <= len(browser_secret) <= 256:
        raise ValueError("Нет привязки браузера")
    found = _find(db, raw_secret)
    row = _locked(db, found.id, found.client_id) if found is not None else None
    if row is None:
        return None
    raw = STATE_PREFIX + secrets.token_urlsafe(32) + (COUNTER_MARK if counter else "")
    changed = db.execute(_step.update().where(
        _step.c.invite_id == row.id, _step.c.provider == provider, _open_step(again))
               .values(status="connected" if live else "waiting", reason=_keep_doubt(None),
                       create_allowed=bool(create_allowed), state_hash=_hash(raw), browser_hash=_hash(browser_secret),
                       state_expires_at=_now() + timedelta(seconds=STATE_TTL))).rowcount
    return raw if changed == 1 else None


def of_state(db, raw_state, provider):
    """id приглашения, начавшего этот вход, или None: только чтобы выбрать cookie браузера. Проверяет все `claim`."""
    _provider(provider)
    if not isinstance(raw_state, str) or not raw_state.startswith(STATE_PREFIX) or len(raw_state) > 256:
        return None
    return db.scalar(sa.select(_step.c.invite_id).where(_step.c.state_hash == _hash(raw_state),
                                                        _step.c.provider == provider))


def claim(db, raw_state, provider, browser_secret):
    """Погасить state до обмена кода. Вызывающий сразу фиксирует транзакцию: дальше идут вызовы сервиса, держать во
    время них блокировки нельзя. Условия проверяются заново при сохранении (`confirm`)."""
    _provider(provider)
    if (not isinstance(raw_state, str) or not raw_state.startswith(STATE_PREFIX) or len(raw_state) > 256
            or not isinstance(browser_secret, str) or not 1 <= len(browser_secret) <= 256):
        return None
    digest = _hash(raw_state)
    step = db.execute(sa.select(_step).where(_step.c.state_hash == digest, _step.c.provider == provider)).one_or_none()
    if step is None:
        return None
    row = _locked(db, step.invite_id, step.client_id)
    if row is None or row.created_by is None:
        return None
    # Условный UPDATE защищает от повторного возврата и от замены state во время ожидания блокировки.
    done = db.execute(_step.update().where(
        _step.c.invite_id == row.id, _step.c.provider == provider,
        _step.c.state_hash == digest, _step.c.browser_hash == _hash(browser_secret),
        _step.c.state_expires_at > _now(), _step.c.status.in_(("waiting", "connected"))
    ).values(state_hash=None, browser_hash=None).returning(  # срок остается: оборвавшийся вход не «ждет» вечно
        _step.c.create_allowed, _step.c.state_expires_at)).one_or_none()
    if done is None:
        return None
    return {"id": row.id, "client_id": row.client_id, "domain": row.domain, "actor_id": row.created_by,
            "create_allowed": done.create_allowed, "counter": raw_state.endswith(COUNTER_MARK),
            "created_at": row.created_at, "attempt": done.state_expires_at,
            "doubt": step.reason in _DOUBT}


def confirm(db, invite_id, client_id):
    """Ссылка все еще действует (не отозвана, не истекла, домен тот же). Держит блокировку до конца транзакции."""
    return _locked(db, invite_id, client_id) is not None


def _attempt(at):
    """Начатый вход, который уже погасили (`claim`) и не начали заново: срок у каждого свой."""
    return sa.and_(_step.c.status.in_(("waiting", "connected")), _step.c.state_hash.is_(None),
                   _step.c.state_expires_at == at)


def current(db, invite_id, provider, attempt):
    """Ответ сервиса относится к последнему входу. Зовут под блокировкой приглашения (`confirm`)."""
    return db.scalar(sa.select(sa.literal(True)).select_from(_step).where(
        _step.c.invite_id == invite_id, _step.c.provider == provider, _attempt(attempt))) is True


def finish(db, invite_id, client_id, provider, status, reason=None, again=False, attempt=None):
    """Итог шага. Неудачный дозапрос (again) работающий доступ не отменяет: шаг остается connected, меняется причина.
    Иначе позднейшая потеря доступа выглядела бы как давний отказ. attempt: ответ именно этого входа (`_attempt`)."""
    _provider(provider)
    if status not in STATUSES or status == "waiting" or reason not in (None, *REASONS):
        raise ValueError("Некорректный статус")
    if _locked(db, invite_id, client_id) is None:
        return False
    if again and status in ("failed", "missing"):
        status, value = "connected", _keep_doubt(reason)
    else:
        value = reason if status == "connected" else _keep_doubt(reason)
    return db.execute(_step.update().where(
        _step.c.invite_id == invite_id, _step.c.provider == provider,
        _open_step(again) if attempt is None else _attempt(attempt))
                      .values(status=status, reason=value,
                              state_hash=None, browser_hash=None, state_expires_at=None)).rowcount == 1


def skip(db, raw_secret, provider, again=False):
    _provider(provider)
    row = _find(db, raw_secret)
    return row is not None and finish(db, row.id, row.client_id, provider, "skipped", again=again)


def doubted(db, client_id, provider):
    """Последний доступ, данный по любой ссылке, был «аккаунт с сайтом не связан». Новая ссылка этого не забывает."""
    reason = db.scalar(sa.select(sa.func.coalesce(_step.c.reason, "")).join(_inv, _inv.c.id == _step.c.invite_id).where(
        _step.c.client_id == client_id, _step.c.provider == provider,
        sa.or_(_step.c.status == "connected", _step.c.reason.in_(_DOUBT))).order_by(_inv.c.created_at.desc()).limit(1))
    return reason in _DOUBT


def statuses(db, client_id):
    """Последнее приглашение клиента, включая истекшее или отозванное. None: ссылок не было.
    ended: почему ссылка больше не действует (revoked, expired); None, если действует или сменился домен."""
    row = db.execute(sa.select(_inv).where(_inv.c.client_id == client_id)
                     .order_by(_inv.c.created_at.desc()).limit(1)).one_or_none()
    if row is None:
        return None
    return {"id": row.id, "active": _active(row) and _site_domain(db, client_id) == row.domain, "domain": row.domain,
            "ended": "revoked" if row.revoked_at is not None else "expired" if row.expires_at <= _now() else None,
            "created_at": row.created_at,
            "expires_at": row.expires_at, "steps": _steps(db, row.id), "repo": _repo(row)}
