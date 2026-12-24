"""Право на работу по одному проекту. Не выдает членство. Меняет только начало срока, когда вышла первая статья
(start_waiting)."""
import logging
import os
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from echo_api import access, domain_moves, service_hold
from echo_api import service_package as sp
from echo_api.finance.finance_db import covers_service, has_payment_history, paid_on_day, start_payments
from echo_api.models import Client, Publication, ServicePackage

log = logging.getLogger(__name__)


_UNCHECKED: ContextVar[bool] = ContextVar("work_access_unchecked", default=False)


@contextmanager
def unchecked():
    """Расчет без проверки оплаты, только для чтения: публичная сводка сервера не должна различаться у внешнего клиента
    с допуском и без него (Issue 1380). `allows` отвечает «да» и не пишет в журнал, `enforcing` отвечает «нет».
    Ничего, что пишет в базу, ходит наружу или выдает доступ, внутри не вызывать."""
    token = _UNCHECKED.set(True)
    try:
        yield
    finally:
        _UNCHECKED.reset(token)


def enforcing() -> bool:
    """До сверки с действующими проектами только наблюдаем. Опечатка не отключает защиту."""
    if _UNCHECKED.get():
        return False
    return os.getenv("ECHO_PAID_ACCESS", "observe").strip().lower() != "observe"


def domain_locked(db: Session, client: Client) -> bool:
    """Платная история остается на исходном домене после паузы, отмены платежа и закрытия пакета."""
    if client.internal or not enforcing():
        return False
    paid = select(ServicePackage.id).where(ServicePackage.client_id == client.id, ServicePackage.kind == "paid")
    return db.scalar(paid.limit(1)) is not None or has_payment_history(db, client.id)


def payment_covers_day(db: Session, pkg: ServicePackage, on: date, *, lock: bool = False) -> bool:
    """До старта проверяем первый день, при сдаче остатка — весь срок пакета."""
    through = max(pkg.started_on, min(on, sp.last_day(pkg)))
    return covers_service(db, pkg, through, on, lock=lock)


def start_term(db: Session, pkg: ServicePackage) -> bool:
    """Начать срок тарифа, если первая статья на сайте уже вышла: первый день срока это день ее выхода по Москве.
    Оплаты вносят до этого дня, поэтому их периоды переносятся вместе со сроком. Вызывающий держит строки клиента и
    пакета."""
    first = db.scalar(select(func.min(Publication.published_at)).where(
        Publication.client_id == pkg.client_id, Publication.channel == "site"))
    if first is None:
        return False
    day, since = first.astimezone(sp.MSK).date(), pkg.start_day
    pkg.awaits_first_article, pkg.started_on = False, day
    db.flush()
    moved = start_payments(db, pkg.client_id, day, since)
    sp.record(db, pkg.client_id, "start", None, pkg, "вышла первая статья")
    access.audit(db, None, "package.start", pkg.client_id, package=str(pkg.id), started_on=day.isoformat(),
                 payments=moved)
    return True


def start_waiting(db: Session) -> Counter:
    """Проход echo-notify: начать сроки, у которых вышла первая статья. День берется из публикации, поэтому задержка
    прохода срок не меняет. Каждый клиент отдельной транзакцией, сбой одного остальных не останавливает."""
    counts: Counter[str] = Counter()
    for client_id in db.scalars(select(ServicePackage.client_id).where(
            ServicePackage.closed_at.is_(None), ServicePackage.awaits_first_article.is_(True))).all():
        try:
            counts["started"] += sp.lock_package(db, client_id)[1]
            db.commit()
        except Exception as e:  # noqa: BLE001 - только тип, без данных клиента; следующий проход повторит
            db.rollback()
            log.warning("start_waiting project=%s error=%s", client_id, type(e).__name__)
            counts["error"] += 1
    return +counts


def paid_projects(on: date):
    """Подзапрос проектов с оплатой за этот день: только для предварительного отбора, решает payment_covers_day."""
    return paid_on_day(on)


def _result(db: Session, client_id, on: date, *, delivery: bool, lock: bool = False,
            setup: bool = False, activating: bool = False) -> str | None:
    if service_hold.service_hold(db, client_id) is not None:
        return "service_hold"
    check = select(Client.internal, domain_moves.is_unissued(Client.id)).where(Client.id == client_id)
    found = db.execute(check).one_or_none()
    if found is None:
        return "missing_project"
    internal, unissued = found
    if unissued and not activating:
        return "unissued"
    if internal:
        return None
    pkg = sp.open_package(db, client_id)
    if pkg is None or pkg.kind != "paid":
        return "paid_package_required"
    if on < pkg.started_on:
        if not setup:
            return "not_started"
        # Покрыт первый день, но дата фактического получения должна быть не позже сегодняшней.
        return None if payment_covers_day(db, pkg, on, lock=lock) else "payment_required"
    last = sp.last_day(pkg)
    if not payment_covers_day(db, pkg, on, lock=lock):
        return "payment_required"
    if on <= last:
        return None
    # B14.3: после срока разрешена только сдача остатка полностью оплаченного пакета.
    if delivery and sp.remaining_of(db, pkg, at=on) > 0:
        return "finishing"
    return "ended"


def _reason(db: Session, client_id, on: date, *, delivery: bool, lock: bool = False,
            setup: bool = False) -> str | None:
    result = _result(db, client_id, on, delivery=delivery, lock=lock, setup=setup)
    return None if result == "finishing" else result


def paid_access(db: Session, client_id) -> bool:
    """Право владельца действующего проекта добавить еще один сайт."""
    return _reason(db, client_id, sp.today(), delivery=False, lock=True) is None


def invitation_access(db: Session, client_id) -> bool:
    """Предоплата открывает настройку до старта, но не производство и не создание других проектов."""
    return _reason(db, client_id, sp.today(), delivery=False, lock=True, setup=True) is None


def activation_access(db: Session, client_id) -> bool:
    """Только выдача новой карточки под блокировкой. Обычное приглашение подготовку не обходит."""
    return (domain_moves.unissued(db, client_id) == "pending" and
            _result(db, client_id, sp.today(), delivery=False, lock=True, setup=True, activating=True) is None)


def _ended_without_replacement(client_id, *, paid_only: bool):
    """Признак для отображения. Даже бесплатный открытый пакет заменяет прежний статус."""
    packages = select(ServicePackage.id).where(ServicePackage.client_id == client_id)
    ended = packages.where(ServicePackage.closed_reason == "ended")
    if paid_only:
        ended = ended.where(ServicePackage.kind == "paid")
    return ended.exists() & ~packages.where(ServicePackage.closed_at.is_(None)).exists()


def project_state(db: Session, client_id) -> str:
    """Короткое пояснение для владельца сайта. Полномочия на действие проверяются заново при запуске."""
    on = sp.today()
    # До старта обещаем начало работ только при действующей предоплате первого дня, как для приглашения.
    reason = _reason(db, client_id, on, delivery=True, setup=True)
    if reason is None:
        pkg = sp.open_package(db, client_id)
        if pkg and (on < pkg.started_on or on > sp.last_day(pkg)):
            if not db.scalar(select(Client.internal).where(Client.id == client_id)):
                return "scheduled" if on < pkg.started_on else "finishing"
        return "enabled"
    if reason == "paid_package_required" and db.scalar(select(_ended_without_replacement(client_id, paid_only=True))):
        return "completed"
    return {"paid_package_required": "setup", "payment_required": "awaiting_payment",
            "ended": "completed"}.get(reason, "paused")


def allows(db: Session, client_id, operation: str, *, on: date | None = None) -> bool:
    """Проверка на границе каждой операции. В журнал не попадают контакты, тариф и суммы."""
    if _UNCHECKED.get():
        return True
    reason = _reason(db, client_id, on or sp.today(), delivery=operation in {
        "topics", "strategy", "approve", "generate", "import", "publish", "merge",
    }, lock=operation == "approve" and enforcing())
    if reason is None:
        return True
    block = enforcing()
    log.info("work_access project=%s operation=%s reason=%s enforced=%s", client_id, operation, reason, block)
    return not block


_MAX_OFFSET = 999999
_MAX_LIMIT = 100


def preview(db: Session, on: date) -> dict:
    """Безопасная сводка. Подробности доступны отдельно при ручной сверке."""
    return _report(db, on)[0]


def _report(db: Session, on: date, *, limit: int | None = None, offset: int = 0) -> list[dict]:
    """Один снимок. Сводка по всем проектам, затем при запросе две независимые страницы по номеру."""
    from sqlalchemy import false, func

    from echo_api.models import AccessGrant

    reasons = Counter()
    blocked = 0
    projects = []
    query = select(Client.id, false())
    if limit is not None:
        # Снятый тариф без замены в сводке по-прежнему означает отсутствие платного пакета.
        # Для сотрудника уточняем причину без запроса на каждый договор.
        query = select(Client.id, _ended_without_replacement(Client.id, paid_only=False)).order_by(Client.id)
    for cid, closed in db.execute(query):
        # Одна проверка на проект. Сдача остатка разрешена, а запуск новых работ уже нет.
        result = _result(db, cid, on, delivery=True)
        delivery = "allowed" if result in (None, "finishing") else result
        reasons[delivery] += 1
        if limit is None or result in (None, "service_hold"):
            continue
        if offset <= blocked < offset + limit:
            launch = "ended" if result == "finishing" else result
            if closed and result == "paid_package_required":
                launch = delivery = "ended"
            projects.append({"project_id": str(cid), "launch": launch, "delivery": delivery})
        blocked += 1

    old = select(AccessGrant.id).where(
        AccessGrant.kind == "client_invite", AccessGrant.used_at.is_(None),
        AccessGrant.invited_client_id.is_(None), AccessGrant.expires_at > func.now())
    count = db.scalar(select(func.count()).select_from(old.subquery()))
    summary = {"day": on.isoformat(), "enforcing": enforcing(), "projects": dict(reasons),
               "unlinked_invites": count}
    if limit is None:
        return [summary]

    next_offset = offset + limit if offset + limit < max(blocked, count) else None
    if next_offset is not None and next_offset > _MAX_OFFSET:
        raise ValueError("Слишком много строк для сверки")
    page = {"blocked_projects": blocked, "limit": limit, "offset": offset, "next_offset": next_offset}
    invites = db.scalars(old.order_by(AccessGrant.id).offset(offset).limit(limit))
    return [summary, page, *projects, *({"invite_id": str(i)} for i in invites)]


def _main(argv=None):
    import argparse
    import json

    from sqlalchemy import text

    from echo_api.database import session_factory

    parser = argparse.ArgumentParser(
        description="Сверка допуска к работам, только чтение.", allow_abbrev=False,
        epilog="Сводка учитывает все проекты по допуску к сдаче. В подробностях нет разрешенных запусков "
               "и проектов на остановке (пауза, отключение сайта, закрытие, удаление или заявка на удаление). "
               "launch означает запуск, delivery — сдачу остатка. Снятый без замены тариф отмечен как ended. "
               "Приглашения только действующие, неиспользованные, без связи с проектом. "
               "Для продолжения передайте next_offset как --offset с тем же лимитом.")
    parser.add_argument("--details", action="store_true", help="Номера проектов и приглашений для сотрудника")
    parser.add_argument("--limit", type=int, help="Строк каждого вида от 1 до 100, по умолчанию 50")
    parser.add_argument("--offset", type=int, help="Пропустить столько строк каждого вида от 0 до 999999")
    args = parser.parse_args(argv)
    if not args.details and (args.limit is not None or args.offset is not None):
        parser.error("Параметры страницы доступны только с --details")
    limit = args.limit if args.limit is not None else 50
    offset = args.offset if args.offset is not None else 0
    if not 1 <= limit <= _MAX_LIMIT or not 0 <= offset <= _MAX_OFFSET:
        parser.error("Недопустимый размер или смещение страницы")
    try:
        with session_factory()() as session:
            session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            rows = _report(session, sp.today(), limit=limit if args.details else None, offset=offset)
    except Exception:
        # Ошибка запроса может содержать параметры. Не выдаем ни их, ни неполный отчет.
        raise SystemExit("Сверка не выполнена") from None
    for row in rows:
        print(json.dumps(row, sort_keys=True))


if __name__ == "__main__":
    _main()
