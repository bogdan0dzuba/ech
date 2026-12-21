"""Публикатор после восстановления базы: запрет отправки и сверка окна (Issue #373, A-DR-01, решение 86).

Беда, которую закрывает модуль. Копия базы снята, когда строка публикации была `pending`; после копии площадка
приняла пост; база потеряна и восстановлена из копии. Строка снова `pending`, истории попытки у нее нет, и публикатор
выпустил бы второй пост (сценарий Т4 отчета аудита). Сверка по ключу маркера в публикаторе была только для `unknown`.

Что делает модуль:
1. Опознание базы (`check`, в начале каждого запуска публикатора). В строке `publisher_guard` хранится
   идентификатор кластера PostgreSQL и oid базы, где публикатор работал. Восстановление по BACKUP.md идет в НОВУЮ базу
   (новый oid), на новом сервере еще и новый кластер, поэтому восстановленная копия несет чужое значение. Несовпадение
   или пропавшая строка: запрет отправки (`hold_since`) и пометка очереди. Запрет можно включить и вручную (`hold`),
   например если базу восстановили способом, при котором oid не поменялся.
2. Пометка очереди (`_mark`): все автоматические строки `pending` и `failed` получают `restore_check`. Такую строку
   публикатор не захватывает, пока сверка с площадкой по ключу маркера не скажет «не найдено» (тогда пометка снимается)
   или «найдено» (строка становится `published`). Площадка без надежной сверки (Telegram, Тильда), неоднозначный ответ
   или смена площадки: строка уходит в `unknown` с решением человека. Строки `publishing` из копии переводит в
   `unknown` обычный разбор зависших попыток (их отметка живости старая). Ручные каналы не трогаются: их публикует
   человек (процедура в BACKUP.md).
3. Новые строки, созданные импортом во время запрета, тоже помечаются (`new_rows_need_check`): статья могла быть
   импортирована и выйти после копии, а затем пропасть вместе с базой; повторный импорт дал бы ей новый ключ.
4. Снять запрет может только человек (`release`, админка, суперадмин со свежим входом), после проверки по
   docs/BACKUP.md: посты на площадках за окно, отзывы доступа, паузы и удаления за окно. Пометки строк снятие запрета
   не снимает: непроверенная строка по-прежнему не уходит.

Публикатор при запрете не отправляет ничего; сверка (только чтение площадки), разбор зависших и оповещения идут.
"""
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from echo_api.models import AuditLog, Publication, PublisherGuard

# идентификатор кластера (pg_control_system, читается ролью приложения) и oid текущей базы; та же строка в миграции 0033
IDENTITY_SQL = (
    "(CASE WHEN has_function_privilege('pg_control_system()', 'EXECUTE') "
    "THEN (SELECT system_identifier::text FROM pg_control_system()) ELSE '-' END) "
    "|| ':' || (SELECT oid::text FROM pg_database WHERE datname = current_database())"
)
# окно, если время последнего запуска неизвестно: копии моложе 36 часов (BACKUP.md), с запасом
FALLBACK_WINDOW = timedelta(hours=48)
REASONS = ("db_identity_changed", "guard_missing", "manual")


class GuardError(Exception):
    """Неверное действие человека (нет подтверждения, пустая причина)."""


@dataclass(frozen=True)
class GuardState:
    held: bool
    hold_since: datetime | None
    hold_reason: str
    window_from: datetime | None
    last_run_at: datetime | None
    released_at: datetime | None
    release_note: str


def db_identity(db: Session) -> str:
    return db.execute(text("SELECT " + IDENTITY_SQL)).scalar_one()


def _row(db: Session, *, lock: bool) -> PublisherGuard | None:
    q = select(PublisherGuard).where(PublisherGuard.id == 1).execution_options(populate_existing=True)
    return db.scalar(q.with_for_update() if lock else q)


def _state(g: PublisherGuard | None) -> GuardState:
    if g is None:  # строки нет: публикатор при первом запуске включит запрет (guard_missing)
        return GuardState(True, None, "guard_missing", None, None, None, "")
    return GuardState(g.hold_since is not None, g.hold_since, g.hold_reason, g.window_from, g.last_run_at,
                      g.released_at, g.release_note)


def state(db: Session) -> GuardState:
    return _state(_row(db, lock=False))


def is_held(db: Session) -> bool:
    """Запрет действует (или строки опознания нет). Вызывается в транзакции захвата: FOR SHARE ждет, пока ручное
    включение запрета (FOR UPDATE) не закончится, поэтому после включения ни одного нового захвата."""
    held = db.execute(text("SELECT hold_since IS NOT NULL FROM publisher_guard WHERE id = 1 FOR SHARE")).scalar()
    return held is None or bool(held)


def held_readonly(db: Session) -> bool:
    """То же, что is_held, без блокировки строки: для показа состояния, в том числе в сессии READ ONLY."""
    held = db.execute(text("SELECT hold_since IS NOT NULL FROM publisher_guard WHERE id = 1")).scalar()
    return held is None or bool(held)


def new_rows_need_check(db: Session) -> bool:
    """Для импорта: новая строка публикации во время запрета помечается на сверку (п. 3 описания модуля). FOR SHARE
    до конца транзакции импорта: включение запрета (FOR UPDATE) ждет коммита импорта и затем помечает его строки, а
    импорт, начатый после включения, видит запрет. Без блокировки импорт, начатый до запрета и закоммиченный после,
    оставлял строку без пометки (приемка «сломай» PR 399, A2)."""
    held = db.execute(text("SELECT hold_since IS NOT NULL FROM publisher_guard WHERE id = 1 FOR SHARE")).scalar()
    return held is None or bool(held)


def _audit_clients(db: Session, client_ids, action: str, now: datetime, **detail) -> None:
    for client_id in sorted(set(client_ids), key=str):
        db.add(AuditLog(client_id=client_id, actor_user_id=None, actor_role="system", action=action, object_id="",
                        detail=detail, created_at=now))


def _mark(db: Session, now: datetime, reason: str) -> int:
    rows = db.execute(
        update(Publication)
        .where(Publication.mode == "auto", Publication.status.in_(("pending", "failed")),
               Publication.restore_check.is_(False))
        .values(restore_check=True, reconcile_after=None, updated_at=now)
        .returning(Publication.client_id)
    ).scalars().all()
    _audit_clients(db, rows, "publication_restore_check", now, reason=reason, rows=len(rows))
    return len(rows)


def _enter(db: Session, g: PublisherGuard, now: datetime, reason: str, window_from: datetime) -> int:
    if g.hold_since is None:
        g.hold_since, g.hold_reason, g.window_from = now, reason, window_from
    else:  # второй повод при действующем запрете: окно только расширяется
        g.window_from = min(g.window_from or window_from, window_from)
    g.alert_pending = True
    g.released_at, g.released_by, g.release_note = None, None, ""
    g.updated_at = now
    return _mark(db, now, reason)


def check(db: Session, now: datetime) -> GuardState:
    """Начало запуска публикатора, в транзакции вызывающего: опознать базу, при несовпадении включить запрет."""
    ident = db_identity(db)
    g = _row(db, lock=True)
    if g is None:
        db.execute(insert(PublisherGuard).values(id=1, db_identity=ident, hold_reason="", alert_pending=False,
                                                 release_note="", updated_at=now).on_conflict_do_nothing())
        g = _row(db, lock=True)
        _enter(db, g, now, "guard_missing", now - FALLBACK_WINDOW)
    elif g.db_identity != ident:
        # окно начинается не позже последнего запуска, записанного в копии: захват после него в копию не попал
        _enter(db, g, now, "db_identity_changed", g.last_run_at or now - FALLBACK_WINDOW)
        g.db_identity = ident
    g.last_run_at = now
    db.flush()
    return _state(g)


def hold(db: Session, now: datetime, *, window_from: datetime) -> int:
    """Ручное включение запрета (CLI `restore-hold`, админка). Возвращает число помеченных строк."""
    if window_from.tzinfo is None:
        raise GuardError("время начала окна: с часовым поясом")
    if window_from > now:
        raise GuardError("начало окна позже текущего времени")
    g = _row(db, lock=True)
    if g is None:
        db.execute(insert(PublisherGuard).values(id=1, db_identity=db_identity(db), hold_reason="",
                                                 alert_pending=False, release_note="", updated_at=now)
                   .on_conflict_do_nothing())
        g = _row(db, lock=True)
    marked = _enter(db, g, now, "manual", window_from)
    db.flush()
    return marked


def _visible(note: str) -> int:
    """Видимые знаки записи: без пробелов и невидимых (U+200B и прочие Cf, управляющие)."""
    return sum(1 for ch in note if not ch.isspace() and unicodedata.category(ch)[0] != "C")


def release(db: Session, now: datetime, *, user_id, note: str, confirmed: bool) -> bool:
    """Снятие запрета человеком после проверки по BACKUP.md. Пометки строк остаются (сверка идет дальше)."""
    note = (note or "").strip()
    if not confirmed:
        raise GuardError("снятие запрета требует подтверждения: проверка по docs/BACKUP.md выполнена")
    if _visible(note) < 10:
        raise GuardError("нужна запись, что проверено (не короче 10 символов)")
    g = _row(db, lock=True)
    if g is None or g.hold_since is None:
        return False
    g.hold_since, g.alert_pending = None, False
    g.released_at, g.released_by, g.release_note = now, user_id, note[:300]
    g.updated_at = now
    db.flush()
    return True


def counts(db: Session) -> dict:
    """Для состояния: сколько строк ждут сверки после восстановления и сколько unknown ждут человека."""
    rows = db.execute(select(Publication.status, func.count()).where(Publication.restore_check.is_(True))
                      .group_by(Publication.status)).all()
    human = db.scalar(select(func.count()).select_from(Publication).where(Publication.status == "unknown",
                                                                         Publication.needs_human.is_(True)))
    return {"restore_check": {s: n for s, n in rows}, "unknown_needs_human": human}
