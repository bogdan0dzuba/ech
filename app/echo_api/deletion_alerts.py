"""Оповещения оператору по заявкам на удаление данных (Issue #627, PR 1; docs/DATA-DELETION.md, раздел 4.3).

Оператор (команда Echo AI) получает в Telegram через `alerts` четыре вида сообщений по действующей заявке:
  submitted        заявка подана (один раз);
  no_decision      14-й день от подачи без решения: решение нужно не позже 18-го дня;
  overdue          заявка перешла в `deletion_overdue` (10 рабочих дней от подачи прошли), остановка полная;
  deadline_near    остается 5 рабочих дней до 30 дней от подачи (для `new` и `approved`).
В тексте нет названия клиента, почты и логинов: только короткий номер заявки (8 знаков ее id) и срок. Telegram
зарубежный сервис (152-ФЗ), поэтому `alerts` не принимает ПДн, а здесь их нет.

Повтор: одно и то же оповещение по заявке не чаще раза в сутки (no_decision, overdue и deadline_near повторяются, пока
заявка не решена и условие верно; submitted один раз). Неудавшаяся отправка повторяется не раньше, чем через час.
За один проход по заявке уходит одно, самое срочное оповещение (deadline_near > overdue > no_decision > submitted).
Состояние хранится в журнале платформы (`platform_audit_log`, действия `deletion.alert.<вид>` и
`deletion.alert_failed.<вид>`, object_id = id заявки, без текстов): новых таблиц и миграции нет.

Запускается проходом публикатора (`python -m echo_api.publishing run`, каждые 5 минут) и вручную:
`python -m echo_api.deletion_alerts`. Любой сбой здесь не меняет результат публикации.
"""
import logging
import sys
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import alerts, tg_format
from echo_api.models import DeletionRequest, PlatformAuditLog
from echo_api.service_hold import (
    DEADLINE_DAYS,
    DEADLINE_WARNING_WORKING_DAYS,
    DECISION_DAY,
    REMINDER_DAY,
    RESPONSE_WORKING_DAYS,
    due_on,
    working_days_before,
)

log = logging.getLogger("echo_api.deletion_alerts")
KINDS = ("deadline_near", "overdue", "no_decision", "submitted")  # от самого срочного
REPEAT = {"deadline_near": timedelta(days=1), "overdue": timedelta(days=1), "no_decision": timedelta(days=1),
          "submitted": None}  # None: один раз
RETRY_FAILED = timedelta(hours=1)
SENT, FAILED = "deletion.alert.", "deletion.alert_failed."
MAX_FAILS_IN_ROW = 3  # Telegram недоступен: остальные заявки ждут следующего прохода, публикатор идет дальше


class Req(NamedTuple):
    """Нужные оповещению поля заявки: строка ORM после закрытия сессии не читается."""
    id: object
    status: str
    created_at: datetime


def number(row: DeletionRequest) -> str:
    """Короткий номер заявки для оповещения и экрана: первые 8 знаков id."""
    return str(row.id)[:8]


def dates(row: DeletionRequest) -> dict:
    """Календарь заявки (даты по UTC): конец срока ответа, срок решения, начало просрочки, срок исполнения."""
    created = row.created_at.astimezone(UTC).date()
    deadline = created + timedelta(days=DEADLINE_DAYS)
    return {"answer": due_on(row.created_at), "overdue_from": due_on(row.created_at) + timedelta(days=1),
            "reminder": created + timedelta(days=REMINDER_DAY), "decision": created + timedelta(days=DECISION_DAY),
            "near": working_days_before(deadline, DEADLINE_WARNING_WORKING_DAYS), "deadline": deadline}


def current_kind(row: DeletionRequest, today: date) -> str | None:
    """Самое срочное оповещение, условие которого верно сегодня; None: оповещать не о чем."""
    d = dates(row)
    if row.status in ("new", "approved") and today >= d["near"]:
        return "deadline_near"
    if row.status != "new":
        return None
    if today >= d["overdue_from"]:
        return "overdue"
    if today >= d["reminder"]:
        return "no_decision"
    return "submitted"


BUTTON = ("Открыть заявки", "/admin/clients#deletion")


def text_for(kind: str, row: DeletionRequest) -> tg_format.Alert:
    """Простой текст и та же суть таблицей: номер заявки, сроки и что сделать."""
    d = dates(row)
    n = number(row)
    answer, decision = d["answer"].isoformat(), d["decision"].isoformat()
    if kind == "submitted":
        plain = ("Echo AI: подана заявка на удаление данных клиента, номер %s. Срок ответа до %s (%d рабочих дней). "
                 "Публикация, правки сайта, IndexNow, генерация и импорт статей клиента остановлены; решает суперадмин."
                 % (n, answer, RESPONSE_WORKING_DAYS))
        head, rows = "Заявка на удаление данных", [
            ["Заявка", n], ["Ответить до", answer], ["Остановлено", "Публикация, правки сайта, IndexNow, статьи"],
            ["Что сделать", "Решает суперадмин"]]
    elif kind == "no_decision":
        plain = ("Echo AI: заявка на удаление данных %s без решения 14 дней. Решение нужно не позже %s (18-й день от "
                 "подачи); срок ответа клиенту до %s." % (n, decision, answer))
        head, rows = "Удаление данных: нет решения", [["Заявка", n], ["Решить до", decision], ["Ответить до", answer]]
    elif kind == "overdue":
        plain = ("Echo AI: заявка на удаление данных %s просрочена: срок ответа %s прошел. У клиента остановлены также "
                 "сборщики чисел, проверка токенов и сводки. Решение нужно не позже %s." % (n, answer, decision))
        head = "Удаление данных просрочено"
        rows = [["Заявка", n], ["Ответить было до", answer], ["Решить до", decision],
                ["Остановлено", "Также сбор чисел, проверка токенов и сводки"]]
    else:
        deadline = d["deadline"].isoformat()
        plain = ("Echo AI: по заявке на удаление данных %s остается 5 рабочих дней до 30 дней от подачи (срок %s). "
                 "Исполнение разрешает владелец." % (n, deadline))
        head, rows = "Удаление данных: 5 рабочих дней", [["Заявка", n], ["Срок", deadline],
                                                        ["Что сделать", "Разрешить исполнение (владелец)"]]
    return tg_format.card(plain, head, rows, BUTTON)


def _last(db: Session, row: DeletionRequest, kind: str):
    """Последняя запись об отправке этого вида: (удалось ли, время) или None."""
    found = db.execute(select(PlatformAuditLog.action, PlatformAuditLog.created_at)
                       .where(PlatformAuditLog.object_id == str(row.id),
                              PlatformAuditLog.action.in_((SENT + kind, FAILED + kind)))
                       .order_by(PlatformAuditLog.created_at.desc(), PlatformAuditLog.id.desc()).limit(1)).first()
    if found is None:
        return None
    return found.action.startswith(SENT), found.created_at


def due_now(db: Session, row: DeletionRequest, kind: str, moment: datetime) -> bool:
    last = _last(db, row, kind)
    if last is None:
        return True
    ok, at = last
    if not ok:
        return moment - at >= RETRY_FAILED
    repeat = REPEAT[kind]
    return repeat is not None and moment - at >= repeat


def run(factory, notify=alerts.send, now: datetime | None = None) -> Counter:
    """Один проход по действующим заявкам. Возвращает счетчики без номеров и имен."""
    counts: Counter = Counter()
    moment = now or datetime.now(UTC)
    today = moment.astimezone(UTC).date()
    with factory() as db:
        rows = [Req(*r) for r in db.execute(
            select(DeletionRequest.id, DeletionRequest.status, DeletionRequest.created_at)
            .where(DeletionRequest.status.in_(("new", "approved")))
            .order_by(DeletionRequest.created_at, DeletionRequest.id))]
        db.rollback()
    fails = 0
    for row in rows:
        if fails >= MAX_FAILS_IN_ROW:
            break
        kind = current_kind(row, today)
        if kind is None:
            counts["nothing"] += 1
            continue
        with factory() as db:
            if not due_now(db, row, kind, moment):
                counts["waiting"] += 1
                db.rollback()
                continue
            try:
                ok = bool(notify(text_for(kind, row)))
            except Exception as e:  # noqa: BLE001 - сбой отправки не должен останавливать остальные заявки
                log.error("Оповещение по заявке %s не отправлено: %s", number(row), type(e).__name__)
                ok = False
            db.add(PlatformAuditLog(actor_user_id=None, actor_role="system", action=(SENT if ok else FAILED) + kind,
                                    object_id=str(row.id), detail={}, created_at=moment))  # часы прохода, не сервера
            db.commit()
        fails = 0 if ok else fails + 1
        counts[("sent_" if ok else "failed_") + kind] += 1
    return counts


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    from echo_api.database import session_factory

    try:
        counts = run(session_factory())
    except Exception as e:  # noqa: BLE001 - база недоступна и т. п.
        log.error("Оповещения по заявкам на удаление: сбой (%s)", type(e).__name__)
        return 1
    print("итог: " + (", ".join("%s=%d" % kv for kv in sorted(counts.items())) or "заявок нет"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
