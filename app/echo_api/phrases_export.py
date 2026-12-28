"""Общие фразы об услугах для автора тем: файл topic-phrases.txt канала входа в ech-content (Issue #1773).

Катя 28.12.2026 разрешила передавать запросы внешних клиентов только маскированными. Список собирает
queries_export.masked, здесь решается, когда его выдать, заменить и забрать. В файле одни фразы по алфавиту: ни чисел,
ни дат, ни сайта, ни слова о том, откуда они. Два наших сайта (queries_export.SITES) идут своим файлом с числами и сюда
не попадают.

- Файл меняется не чаще раза в REFRESH. Анкета, имя, адрес или правила маски сменились: прежняя фраза могла стать
  названием клиента, поэтому список собирается заново сразу, а пока собрать нельзя, файл пуст.
- Доступа больше нет, удаление запрошено, домен не разобрать или после маски осталось меньше трех фраз: файл заменяется
  пустым WITHDRAWN. Из истории git его убирает удаление данных (docs/DATA-DELETION.md, раздел 7).
- Временный сбой сбора и остановленное обслуживание файл не трогают, но не дольше KEEP.
"""
import json
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import access, query_mask
from echo_api import brief as brief_mod
from echo_api import queries_export as qe
from echo_api.models import PlatformAuditLog, now

NAME = "topic-phrases.txt"
ACTION = "content_input.phrases"
HEAD = "# topic_phrases=1\n"
WITHDRAWN = HEAD + "# withdrawn=1\n"
EMPTY = qe.sha(WITHDRAWN)
CODE = qe.sha(Path(query_mask.__file__).read_text(encoding="utf-8"))


def _rule(db: Session, client_id) -> str | None:
    """От чего зависит маска, кроме самих запросов. None: анкеты нет или домен не разобрать, то есть как называют
    клиента, неизвестно."""
    brief = brief_mod.get(db, client_id)
    if brief is None:
        return None
    try:
        names = qe.identity(db, client_id, brief.data)
    except UnicodeError:
        return None
    return qe.sha(json.dumps([CODE, names, brief.data], ensure_ascii=False, sort_keys=True))


def last_log(db: Session, client_id):
    log = PlatformAuditLog
    return db.execute(select(log.created_at, log.detail).where(log.action == ACTION, log.object_id == str(client_id))
                      .order_by(log.created_at.desc(), log.id.desc()).limit(1)).first()


def _note(db: Session, client_id, before, **detail) -> None:
    """Журнал платформы до выдачи, одна запись на содержимое; фиксирует вызывающий. Самих фраз в нем нет."""
    if before is None or before.detail != detail:
        access.audit(db, None, ACTION, client_id, **detail)


def withdrawal(db: Session, client_id, have: str | None) -> str | None:
    """Пустой файл взамен лежащего в ech-content, если передавать фразы больше нельзя. Нужен и клиенту, которого канал
    пропускает: отзыв не ждет, пока обслуживание возобновят или бриф одобрят."""
    if have in (None, EMPTY):
        return None
    _, why = qe.snapshot(db, client_id)
    host, rule, before = qe.host_of(db, client_id), _rule(db, client_id), last_log(db, client_id)
    known = before is not None and now() - before.created_at < qe.KEEP and (
        before.detail["host"], before.detail["rule"]) == (host, rule)
    if None not in (host, rule) and known and why not in qe.LOST and not brief_mod.deletion_pending(db, client_id):
        return None
    _note(db, client_id, before, sha=EMPTY, rows=0, host=host, rule=None)
    return WITHDRAWN


def pending(db: Session, client_id, have: str | None) -> str | None:
    """Текст, который нужно положить в ech-content, или None. have: sha256 файла, который там лежит."""
    row, _ = qe.snapshot(db, client_id)  # блокирует строку подключения: отзыв ждет этой записи
    host, rule = qe.host_of(db, client_id), _rule(db, client_id)
    if None in (host, row, rule) or qe.own_site(host):
        return withdrawal(db, client_id, have)
    lies, before = have or EMPTY, last_log(db, client_id)
    recent = before is not None and now() - before.created_at < qe.REFRESH
    if recent and (before.detail["sha"], before.detail["host"], before.detail["rule"]) == (lies, host, rule):
        return None
    phrases = qe.masked(db, client_id)
    text = HEAD + "".join(p + "\n" for p in phrases) if phrases else WITHDRAWN
    # прежняя запись старше недели: пишется новая и с тем же списком, от нее считаются пауза и KEEP
    _note(db, client_id, before if recent else None, sha=qe.sha(text), rows=len(phrases), host=host, rule=rule)
    return None if qe.sha(text) == lies else text


def sent(db: Session, client_id) -> dict | None:
    """Для сотрудника: сколько фраз ушло автору тем в последний раз, без самих фраз. None: ничего не решалось."""
    found = [(at.created_at, at.detail["rows"], masked) for at, masked in
             ((qe.last_log(db, client_id), False), (last_log(db, client_id), True)) if at is not None]
    if not found:
        return None
    at, rows, masked = max(found)
    return {"count": rows, "at": at.isoformat(), "masked": masked}
