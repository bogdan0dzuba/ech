"""Один проход почасовой очереди. Внешний таймер подключается отдельно."""
import datetime as dt
from decimal import ROUND_CEILING, Decimal
import sqlite3
from zoneinfo import ZoneInfo

MSK = ZoneInfo("Europe/Moscow")


class NotStarted(RuntimeError):
    """Подтверждено, что платный запрос не отправлялся. Очередь может идти дальше."""


def next_tick(now):
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("нужно время с часовым поясом")
    start = now.astimezone(MSK).replace(minute=35, second=0, microsecond=0)
    return start if start > now else start + dt.timedelta(hours=1)


def tick(*, db_path, now, enabled, queue, admitted_projects, dispatch):
    """Один постоянный журнал на все запуски. Запрос next строго по решению 948.

    admitted_projects возвращает проверенное соответствие slug -> id из серверного
    допуска. dispatch повторно проверяет id, план, бюджет и захват конкретной работы, возвращает True после
    завершения или поднимает NotStarted. Любой другой исход оставляет running и останавливает очередь до сверки.
    """
    if enabled is not True:
        return "disabled"
    slot = next_tick(now) - dt.timedelta(hours=1)
    if now.astimezone(MSK) - slot >= dt.timedelta(minutes=10):
        return "outside_window"
    if not db_path or str(db_path) == ":memory:":
        raise ValueError("нужно постоянное хранилище")
    db = sqlite3.connect(db_path, timeout=15)
    try:
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS author_ticks (slot TEXT PRIMARY KEY, state TEXT NOT NULL)")
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM author_ticks WHERE state='running' OR slot>=? LIMIT 1",
                          (slot.isoformat(),)).fetchone():
                return "already_claimed"
            db.execute("INSERT INTO author_ticks VALUES (?, 'running')", (slot.isoformat(),))
        def finish(state):
            with db:
                db.execute("UPDATE author_ticks SET state=? WHERE slot=?", (state, slot.isoformat()))

        try:
            item = queue()["next"]
            project = admitted_projects().get(item["slug"]) if item is not None else None
        except Exception:
            finish("read_error")  # до dispatch ничего не оплачено: следующий час читает заново
            raise
        result = "idle"
        if item is not None:
            if not project:
                result = "not_admitted"
            elif item["action"] not in ("topics", "articles", "review", "merge_topics"):
                result = "needs_attention"
            else:
                # При потере ответа оставляем running до явной сверки.
                try:
                    if dispatch(project, item) is not True:
                        raise RuntimeError("нет подтверждения завершения задания")
                    result = "done"
                except NotStarted:
                    result = "not_started"
        finish(result)
        return result
    finally:
        db.close()


def run_reserved(*, ledger, daily_limit, monthly_limit, now, **job):
    """Резерв на одну работу до первого обращения. Сверка факта отдельно.

    NotStarted: запроса не было, резерв снят. Прочие ошибки после отправки держат резерв до сверки.
    """
    from uuid import UUID
    from author_claim import work_digest
    from author_ledger import LedgerError
    from author_run import execute_one
    from router_budget import REQUESTS_PER_ARTICLE

    identity = job["identity"]
    work = work_digest(**identity)
    project = identity["client_id"]
    if job["admitted"](job["slug"], work) is not True:
        raise NotStarted("нет допуска к резерву")
    router = job["router"]
    if router.attempts or router.requests or router.budget.requests:
        raise ValueError("нужен новый исполнитель на одну работу")
    amount = router.budget.check_plan(identity["topic_ids"], REQUESTS_PER_ARTICLE)
    # Журнал хранит миллионные доли рубля. Округление вверх, чтобы резерв не стал меньше стоимости.
    amount = amount.quantize(Decimal("0.000001"), rounding=ROUND_CEILING)
    ident = UUID(hex=work[:32])
    try:
        ledger.reserve(ident, project, amount, daily_limit, monthly_limit, now)
    except LedgerError as exc:
        raise NotStarted(str(exc)) from exc
    try:
        result = execute_one(**job)
    except Exception as exc:
        # Счетчик растет до отправки, поэтому ноль доказывает, что запроса не было.
        if router.requests:
            ledger.unknown(ident)
            raise
        ledger.release(ident)
        raise NotStarted("платный запрос не отправлен") from exc
    # Подтверждение от поставщика приходит отдельно. Расчет по usage
    # не является подтверждением списания. До сверки остается полный резерв.
    return ident, result
