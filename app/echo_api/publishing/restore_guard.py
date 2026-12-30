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
   `unknown` обычный разбор зависших попыток (их отметка живости старая). Строка сайта, у клиента которой площадка не
   подключена (`no_adapter`), сверить нечем: согласованная и наступившая, она через 6 проходов сверки уходит туда же;
   анонс канала без площадки так же, если статья уже на сайте.
   Ручные строки: п. 9.
3. Новые строки, созданные импортом во время запрета, тоже помечаются (`new_rows_need_check`): статья могла быть
   импортирована и выйти после копии, а затем пропасть вместе с базой; повторный импорт дал бы ей новый ключ.
4. Снять запрет может только человек (`release`, админка, суперадмин), после проверки по
   docs/BACKUP.md: посты на площадках за окно, отзывы доступа, паузы и удаления за окно. Пометки строк снятие запрета
   не снимает: непроверенная строка по-прежнему не уходит. Снятие отказывает в неопознанной базе (опознание не
   совпадает: восстановлена из копии, снятой во время запрета) и записывает время снятия как последний запуск.
   Ручной запрет (`hold`) записывает опознание текущей базы и время запуска (отсчет п. 6). Любое новое включение запрета (публикатор, человек)
   переносит его начало на сейчас, даже если запрет уже действовал: импорт из копии не засчитывается.
5. Повторный импорт до снятия (Issue #622, A5-02, решение 1259). Статья, импортированная после копии и
   потерянная вместе с базой, при новом импорте получает новый id и новый ключ маркера: сверка окна ее пост не найдет.
   Пока запрет действует, новая строка помечается (п. 3), и сверка отдает ее человеку (WordPress видит занятый slug);
   после снятия пометки нет, и вышел бы второй пост. Поэтому `release` отказывает, пока после включения запрета не
   было полного импорта обоих источников (`content_import_mark`: релиз и ech-content), начатого не раньше часа до
   снятия (IMPORT_FRESH): отметка из копии, снятой во время запрета и восстановленной с прежним опознанием (откат
   снимка диска), иначе засчиталась бы (С4). ech-content можно пропустить
   явным решением (`without_ext`), только если в базе нет ни одного его импорта (доставка не настроена).
   Полный импорт принимает не каждый файл: клиента нет в базе, остановка обслуживания, нет оплаченного доступа, потолок
   месяца, черновик (`skipped`, `capped`, `withdrawn`, `refused`). Такая статья могла выйти до аварии, а в базу попадет
   уже после снятия, когда человек вернет клиента, оплату или потолок, и часто с новой датой: статью прошлого месяца
   импорт с потолком иначе не примет. Поэтому полный импорт во время запрета в одной транзакции со своей отметкой
   записывает непринятые статьи (`restore_unaccepted`), и строка, созданная для такой статьи позже, помечается на
   сверку при любой дате. Прием статьи запись не удаляет: вариант канала могут вернуть в файл отдельным импортом, и его
   строка тоже новая. Запись уходит только с данными клиента. Кроме того, после снятия помечается любая новая строка с датой не позже `released_at`
   и новая строка канала у статьи, которая была в базе к снятию.
6. Разрыв по времени (Issue #622, A5-03). Откат снимка диска VPS и восстановление поверх той же базы сохраняют
   опознание, поэтому п. 1 их не видит. Но последний запуск в такой базе старый: если с `last_run_at` прошло больше
   RUN_GAP или он в будущем больше чем на CLOCK_SKEW, запрет включается сам (`run_gap`), окно от `last_run_at`.
   Ложный запрет после долгого простоя (таймер выключали, сервер стоял) снимает человек тем же порядком.
7. Выгрузка блогов (`blog.export_all`, A12-03) при запрете, пропавшей строке или смене опознания отказывает
   (`publish_block`): восстановленная база с меньшим числом блогов иначе сняла бы страницы через час, еще до первого
   запуска публикатора (его таймер может быть выключен). По той же проверке (`outbound_block`, Issue #1635) стоят сводки,
   отчеты и письма клиентам, приходы на счет, аудиты сотрудникам, настройка сайтов, правка записей WordPress
   (site_edit.py), добавление сайта в Google и отправка карты сайта в Вебмастер.
8. Решения клиентов (решение 1277). Отказ, просьба о правках и согласование после копии пропали вместе с базой, а
   автоматическое принятие выпустило бы отклоненную статью. Поэтому снятие запрета записывает у каждой статьи на
   рассмотрении событие CLIENT_DECIDES: сама она уже не принимается, решает клиент. То же получает статья, которую импорт
   во время запрета не принял и принял позже, и принятая системой, но не вышедшая (решение 1958): сама она выходит как
   принята, а версию, которую импорт обновит до выхода, решает клиент, потому что его просьба о правках могла пропасть.
   Запрет только из-за разрыва по времени (run_gap) остальным событий не дает: чаще всего это простой, а после
   настоящего восстановления BACKUP.md требует ручного запрета.
9. Ручные строки (Issue #426): отметка «Вышло» после копии пропала, и кабинет предложил бы человеку тот же текст второй
   раз. Взятая на ручную публикацию строка сайта сразу уходит в `unknown` («Ждет решения»). Пост ручного канала человек
   мог выложить, только если статья уже была на сайте, поэтому его строка помечается (`restore_check`) и ждет итога по
   сайту (`settle_manual`): статья вышла до снятия запрета, спрашиваем человека; не вышла, пометка снимается. Блог на
   поддомене сверкой ничего не доказывает (`BLOG_NOT_CHECKED`): срок статьи наступил, значит тоже спрашиваем. При
   `run_gap` ручные строки не трогаются по той же причине, что в п. 8. Строку, созданную импортом, помечает и решает
   сам импорт (`asks_manual`), не дожидаясь прохода публикатора.

Публикатор при запрете не отправляет ничего; сверка (только чтение площадки), разбор зависших и оповещения идут.
"""
import hashlib
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import and_, delete, func, or_, select, text, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, aliased

from echo_api.models import (
    Article,
    AuditLog,
    Client,
    ContentImportMark,
    Publication,
    PublisherGuard,
    RestoreUnaccepted,
)

# идентификатор кластера (pg_control_system, читается ролью приложения) и oid текущей базы; та же строка в миграции 0033
IDENTITY_SQL = (
    "(CASE WHEN has_function_privilege('pg_control_system()', 'EXECUTE') "
    "THEN (SELECT system_identifier::text FROM pg_control_system()) ELSE '-' END) "
    "|| ':' || (SELECT oid::text FROM pg_database WHERE datname = current_database())"
)
# окно, если время последнего запуска неизвестно: копии моложе 8 часов (BACKUP.md), с запасом
FALLBACK_WINDOW = timedelta(hours=48)
# разрыв между запусками (п. 6): таймер раз в 5 минут, проход до 10 минут; час без запуска это простой или откат
RUN_GAP = timedelta(hours=1)
CLOCK_SKEW = timedelta(minutes=5)  # последний запуск «в будущем» на столько еще не считается откатом часов
# импорт для снятия запрета свежий: отметка импорта, пришедшая в базу из копии (снята во время запрета, восстановлена
# с прежним опознанием, приемка PR 697 С4), старше этого срока, если копию восстановили позже чем через час после импорта
IMPORT_FRESH = timedelta(hours=1)
REASONS = ("db_identity_changed", "guard_missing", "manual", "run_gap")
CLIENT_DECIDES = "article_restore_waits"  # событие журнала: статья ждет решения клиента (п. 8)
ASK_MANUAL = "restore_window: manual"  # причина ручной строки, отданной человеку (п. 9)
BLOG_NOT_CHECKED = "restore_not_found: blog"  # строка сайта-блога: повтор безопасен, но вышла ли статья, неизвестно
IMPORT_SOURCES = ("release", "ext")  # content/ релиза (публичные клиенты) и закрытый ech-content (внешние)


class GuardError(Exception):
    """Неверное действие человека (нет подтверждения, пустая причина). code: какой это отказ, для текста на экране."""

    def __init__(self, text: str, code: str = "bad_window"):
        super().__init__(text)
        self.code = code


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


def article_key(client_slug: str, slug: str) -> str:
    """Ключ статьи в `restore_unaccepted`: sha256, чтобы имени клиента в служебной таблице не было. Каталог клиента и
    slug статьи не содержат `/`, поэтому разные пары одну строку не дают."""
    return hashlib.sha256(("%s/%s" % (client_slug, slug)).encode("utf-8")).hexdigest()


def client_key(client_slug: str) -> str:
    """Ключ клиента в `restore_unaccepted`: по нему записи удаляются вместе с данными клиента."""
    return hashlib.sha256(client_slug.encode("utf-8")).hexdigest()


def _article_key(db: Session, client_id, slug: str) -> str:
    return article_key(db.scalar(select(Client.slug).where(Client.id == client_id)) or "", slug)


def new_rows_need_check(db: Session, client_id, slug: str, publish_after: datetime | None,
                        created_at: datetime | None = None) -> bool:
    """Для импорта и анонсов: новая строка публикации во время запрета помечается на сверку (п. 3 описания модуля), а
    после снятия помечается, если импорт во время запрета статью не принял, ее дата не позже снятия или статья уже была
    в базе к снятию (created_at; у новой статьи None): строка канала могла пропасть вместе с базой (п. 5). FOR SHARE до
    конца транзакции импорта: включение запрета (FOR UPDATE) ждет коммита импорта и затем помечает его строки, а
    импорт, начатый после включения, видит запрет. Без блокировки импорт, начатый до запрета и закоммиченный после,
    оставлял строку без пометки (приемка «сломай» PR 399, A2)."""
    row = db.execute(text("SELECT hold_since IS NOT NULL, released_at FROM publisher_guard WHERE id = 1 "
                          "FOR SHARE")).one_or_none()
    if row is None or row[0]:
        return True
    if row[1] is not None and (publish_after is None or min(publish_after, created_at or publish_after) <= row[1]):
        return True
    return was_unaccepted(db, client_id, slug)


def was_unaccepted(db: Session, client_id, slug: str) -> bool:
    """Импорт во время запрета эту статью не принял (п. 5)."""
    return db.get(RestoreUnaccepted, _article_key(db, client_id, slug)) is not None


def record_unaccepted(db: Session, articles: set[tuple[str, str]], now: datetime) -> int:
    """Статьи (клиент, slug), которых полный импорт не принял (п. 5): записываются, только пока запрет действует, в транзакции отметки
    импорта. Нет записи, нет и отметки, по которой запрет можно снять."""
    if not articles or not is_held(db):
        return 0
    db.execute(insert(RestoreUnaccepted).values([{"key": article_key(c, s), "client_key": client_key(c),
                                                    "noted_at": now} for c, s in sorted(articles)])
               .on_conflict_do_nothing())
    return len(articles)


def forget_client(db: Session, client_slugs) -> None:
    """Удаление данных клиента: его записи о непринятых статьях больше не нужны."""
    db.execute(delete(RestoreUnaccepted).where(RestoreUnaccepted.client_key.in_([client_key(s) for s in client_slugs])))


def _audit_clients(db: Session, client_ids, action: str, now: datetime, **detail) -> None:
    for client_id in sorted(set(client_ids), key=str):
        db.add(AuditLog(client_id=client_id, actor_user_id=None, actor_role="system", action=action, object_id="",
                        detail=detail, created_at=now))


def _mark(db: Session, now: datetime, reason: str, since: datetime) -> int:
    db.execute(update(Publication).where(Publication.restore_check.is_(True), Publication.reconcile_errors > 0)
               .values(reconcile_errors=0, reconcile_after=None).execution_options(synchronize_session=False))
    rows = db.execute(
        update(Publication)
        .where(Publication.mode == "auto", Publication.status.in_(("pending", "failed")),
               Publication.restore_check.is_(False))
        .values(restore_check=True, reconcile_after=None, reconcile_errors=0, updated_at=now)
        .returning(Publication.client_id)
    ).scalars().all()
    _audit_clients(db, rows, "publication_restore_check", now, reason=reason, rows=len(rows))
    if reason == "run_gap":  # п. 9
        return len(rows)
    marked = len(rows) + _ask_manual(db, now, since, Publication.channel == "site") + _flag_manual(db)
    settle_manual(db, now)  # материалы статей, вышедших до копии, человек видит в списке еще до снятия запрета
    return marked


# ---------- ручные строки (п. 9) ----------


def asks_manual(db: Session) -> bool:
    """Спрашивать ли человека о ручных строках: последний запрет не `run_gap`. Для импорта, вместе с
    `new_rows_need_check`: она уже держит строку запрета."""
    g = _row(db, lock=False)
    return g is None or g.hold_reason != "run_gap"


def _ask_manual(db: Session, now: datetime, since: datetime, *where) -> int:
    """Ручные строки, материал которых мог выйти без следа в базе: `unknown`, решает человек (attention.decide)."""
    from .publisher import raise_alert  # внутри функции: publisher сам импортирует этот модуль

    rows = db.execute(
        update(Publication).where(Publication.mode == "manual", Publication.status == "pending", *where)
        .values(status="unknown", attempt_id=func.gen_random_uuid(), attempt_started_at=since, attempt_sha256=None,
                maybe_posted=True, needs_human=True, restore_check=False, reconcile_after=None,
                last_reason=ASK_MANUAL, updated_at=now, **raise_alert(now=now))
        .returning(Publication.client_id, Publication.id).execution_options(synchronize_session=False)).all()
    for client_id, pub_id in rows:
        db.add(AuditLog(client_id=client_id, actor_user_id=None, actor_role="system", action="publication_unknown",
                        object_id=str(pub_id), detail={"reason": ASK_MANUAL}, created_at=now))
    return len(rows)


def _flag_manual(db: Session, *where) -> int:
    return len(db.execute(update(Publication).where(
        Publication.mode == "manual", Publication.status == "pending", Publication.channel != "site",
        Publication.restore_check.is_(False), *where)
        .values(restore_check=True).returning(Publication.id).execution_options(synchronize_session=False)).all())


def settle_manual(db: Session, now: datetime, client_id=None) -> int:
    """Помеченные строки ручных каналов по итогу сайта той же статьи. Статья вышла до снятия запрета: пост мог выйти,
    решает человек. Статья вышла позже или точно не выходила: пометка снимается. Итога по сайту еще нет: строка ждет.
    Ответ человека «не вышло» по сайту это еще не итог: он мог ошибиться, публикатор перед отправкой ищет пост сам.
    Анонс, который сервер возьмет себе (`crosspost.prepare`), не трогаем: там своя сверка. Возвращает, сколько строк
    отдано человеку. Коммит делает вызывающий."""
    from . import crosspost  # внутри функции: crosspost сам импортирует этот модуль

    db.flush()
    g = _row(db, lock=False)
    if g is None:
        return 0
    edge = now if g.hold_since is not None else g.released_at
    if edge is None:  # запрета не было: помеченных строк нет
        return 0
    site = aliased(Publication)
    out_at = func.coalesce(site.attempt_started_at, site.published_at)

    def site_is(*where):
        return select(site.id).where(site.article_id == Publication.article_id, site.channel == "site",
                                     *where).correlate(Publication).exists()

    due = or_(Article.publish_after.is_(None), Article.publish_after <= now)
    blog = site_is(site.status == "pending", site.last_reason == BLOG_NOT_CHECKED,
                   select(Article.id).where(Article.id == site.article_id, due).correlate(site).exists())
    answered = and_(site.attempt_started_at.is_not(None), site.attempt_sha256.is_(None))
    clean = or_(site_is(site.status == "published", out_at > edge),
                and_(site_is(site.status.in_(("pending", "failed")), site.restore_check.is_(False), ~answered), ~blog))
    mine = () if client_id is None else (Publication.client_id == client_id,)
    if g.hold_since is None and g.hold_reason != "run_gap":
        # строка, созданная импортом после снятия: проходы идут чаще RUN_GAP, иначе запрет включится снова (п. 6)
        _flag_manual(db, *mine, Publication.last_reason == "", Publication.maybe_posted.is_(False),
                     Publication.created_at > max(edge, now - RUN_GAP), ~clean)
    flagged = (*mine, Publication.channel != "site", Publication.restore_check.is_(True))
    db.execute(update(Publication).where(Publication.mode == "manual", Publication.status == "pending", *flagged, clean)
               .values(restore_check=False).execution_options(synchronize_session=False))
    return _ask_manual(db, now, g.window_from or edge - FALLBACK_WINDOW, *flagged,
                       or_(blog, site_is(site.status == "published", or_(out_at.is_(None), out_at <= edge))),
                       tuple_(Publication.client_id, Publication.article_id, Publication.channel)
                       .not_in(crosspost.waiting(now)))


def _enter(db: Session, g: PublisherGuard, now: datetime, reason: str, window_from: datetime) -> int:
    # Начало запрета всегда переносится на сейчас, даже если запрет уже действует: запрет и отметки импорта могли
    # прийти из копии, снятой во время прежнего запрета, и импорт «после включения» из копии засчитался бы
    # (приемка «сломай» PR 697, С3). Окно только расширяется.
    g.window_from = window_from if g.hold_since is None else min(g.window_from or window_from, window_from)
    g.hold_since, g.hold_reason = now, reason
    g.alert_pending = True
    g.released_at, g.released_by, g.release_note = None, None, ""
    g.updated_at = now
    return _mark(db, now, reason, g.window_from)


def check(db: Session, now: datetime, *, run_gap: timedelta | None = RUN_GAP) -> GuardState:
    """Начало запуска публикатора, в транзакции вызывающего: опознать базу, при несовпадении или разрыве по времени
    (п. 6) включить запрет. run_gap=None выключает разрыв (только тесты с перескоком поддельных часов)."""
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
    elif run_gap is not None and g.last_run_at is not None and (now - g.last_run_at > run_gap
                                                                 or g.last_run_at > now + CLOCK_SKEW):
        # откат снимка VPS или восстановление поверх той же базы (п. 6); время в будущем: окно не известно
        # прежнюю причину действующего запрета не стираем: по ней снятие решает, ждут ли статьи клиента (п. 8)
        _enter(db, g, now, g.hold_reason if g.hold_since is not None else "run_gap",
               g.last_run_at if g.last_run_at <= now else now - FALLBACK_WINDOW)
    g.last_run_at = now
    db.flush()
    return _state(g)


def hold(db: Session, now: datetime, *, window_from: datetime) -> int:
    """Ручное включение запрета (CLI `restore-hold`, админка). Возвращает число помеченных строк. Записывает
    опознание текущей базы: человек сказал, что эта база восстановлена, и снятие дальше идет в ней (С1, С3)."""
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
    # отсчет разрыва (п. 6) от ручного запрета: иначе первый запуск публикатора после restore-hold в базе со старым
    # last_run_at перенес бы начало запрета еще раз, и импорт между ними не засчитался бы
    g.db_identity, g.last_run_at = db_identity(db), now
    db.flush()
    return marked


def _visible(note: str) -> int:
    """Видимые знаки записи: без пробелов и невидимых (U+200B и прочие Cf, управляющие)."""
    return sum(1 for ch in note if not ch.isspace() and unicodedata.category(ch)[0] != "C")


def imports(db: Session) -> dict:
    """Последний полный импорт по источнику (п. 5) или None."""
    marks = {m.source: m for m in db.scalars(select(ContentImportMark).execution_options(populate_existing=True))}
    return {s: marks.get(s) for s in IMPORT_SOURCES}


def missing_imports(db: Session, hold_since: datetime | None, now: datetime, *, without_ext: bool = False) -> list[str]:
    """Источники без свежего полного импорта (п. 5): начатого после включения запрета и не раньше IMPORT_FRESH до
    `now`. ech-content пропускается только по `without_ext` и только если его импортов в базе нет вовсе."""
    since = None if hold_since is None else max(hold_since, now - IMPORT_FRESH)
    out = []
    for source, m in imports(db).items():
        # отметка «из будущего» (часы сервера уходили вперед) свежей не считается: срок иначе не действует (Ж2)
        if m is not None and since is not None and since <= m.started_at <= now + CLOCK_SKEW:
            continue
        if source == "ext" and without_ext and m is None:
            continue
        out.append(source)
    return out


def record_import(db: Session, source: str, *, sha: str, commit_time: int | None, missing: int, rc: int,
                  started_at: datetime, finished_at: datetime) -> None:
    """Отметка полного импорта (п. 5): только `import-release` с кодом 0 или 3, в транзакции вызывающего."""
    if source not in IMPORT_SOURCES or rc not in (0, 3):
        raise ValueError("отметка импорта: источник release|ext и код 0|3")
    values = dict(sha=sha, commit_time=commit_time, missing=missing, rc=rc, started_at=started_at,
                  finished_at=finished_at)
    db.execute(insert(ContentImportMark).values(source=source, **values)
               .on_conflict_do_update(index_elements=[ContentImportMark.source], set_=values))


def publish_block(db: Session) -> str | None:
    """Для выгрузки блогов (п. 7): причина отказа или None. Только чтение: запрет включает публикатор или человек."""
    g = _row(db, lock=False)
    if g is None:
        return "guard_missing"
    if g.hold_since is not None:
        return "restore_hold"
    if g.db_identity != db_identity(db):
        return "db_identity_changed"
    return None


def outbound_block(db: Session) -> str | None:
    """Для сводок, писем, настройки и правки сайтов (Issue #1635): почему наружу сейчас не пишем, или None. То же, что
    publish_block, но запрет из-за разрыва по времени назван отдельно (`run_gap`): это чаще простой, и неотправленное
    после него ждет, а после восстановления из копии отменяется, потому что могло уйти раньше."""
    reason = publish_block(db)
    if reason == "restore_hold" and _state(_row(db, lock=False)).hold_reason == "run_gap":
        return "run_gap"
    return reason


def _client_decides(db: Session, now: datetime) -> None:
    """После восстановления базы статьи на рассмотрении ждут клиента, а у принятых системой его ждет следующая версия
    (п. 8). Начатая отправка не исключение: владелец сайта закроет PR, и импорт снова примет новый текст."""
    out = select(Publication.id).where(Publication.article_id == Article.id, Publication.channel == "site",
                                       Publication.status == "published").correlate(Article).exists()
    accepted = and_(Article.status == "approved", Article.approved_by.is_(None), ~out)
    for client_id, article_id, status in db.execute(
            select(Article.client_id, Article.id, Article.status)
            .where(Article.source == "import", or_(Article.status == "in_review", accepted))
            .order_by(Article.client_id, Article.id)).all():
        db.add(AuditLog(client_id=client_id, actor_user_id=None, actor_role="system", action=CLIENT_DECIDES,
                        object_id=str(article_id), detail={"accepted": True} if status == "approved" else {},
                        created_at=now))


def release(db: Session, now: datetime, *, user_id, note: str, confirmed: bool, without_ext: bool = False) -> bool:
    """Снятие запрета человеком после проверки по BACKUP.md. Пометки строк остаются (сверка идет дальше).
    Отказ, пока после включения запрета не было полного импорта обоих источников (п. 5)."""
    note = (note or "").strip()
    if not confirmed:
        raise GuardError("снятие запрета требует подтверждения: проверка по docs/BACKUP.md выполнена", "not_confirmed")
    if _visible(note) < 10:
        raise GuardError("нужна запись, что проверено (не короче 10 символов)", "note_short")
    g = _row(db, lock=True)
    if g is None or g.hold_since is None:
        return False
    if g.db_identity != db_identity(db):
        # база не та, где включен запрет: восстановлена из копии, снятой во время запрета (С3). Запрет и отметки
        # импорта в ней из копии; сначала опознать базу заново (запуск публикатора или restore-hold), затем импорт
        raise GuardError("база восстановлена или перенесена после включения запрета: сначала включите запрет заново "
                         "(restore-hold или запуск публикатора), затем полный импорт (docs/BACKUP.md)", "base_changed")
    missing = missing_imports(db, g.hold_since, now, without_ext=without_ext)
    if missing:
        names = {"release": "статьи релиза (echo-ctl content-import)", "ext": "ech-content (доставка с reimport)"}
        hint = ("; без ech-content можно, только если его импортов в базе нет: в базе есть"
                if "ext" in missing and without_ext else "")
        raise GuardError("сначала полный импорт после включения запрета и не раньше часа назад: "
                         + ", ".join(names[s] for s in missing) + hint
                         + ". Импорт с кодом 1 не засчитывается: ошибку в его отчете нужно исправить (brief_mismatch:"
                         " снова выгрузить бриф клиента). После восстановления базы или отката снимка диска сначала"
                         " restore-hold, даже если запрет уже действует, затем импорт (docs/BACKUP.md)", "import_needed")
    if g.hold_reason != "run_gap":
        _client_decides(db, now)
        _flag_manual(db, Publication.created_at >= g.hold_since, Publication.last_reason == "",
                     Publication.maybe_posted.is_(False))  # созданные импортом за время запрета (п. 9)
    g.hold_since, g.alert_pending = None, False
    g.released_at, g.released_by, g.release_note = now, user_id, note[:300]
    # отсчет разрыва от снятия: человек подтвердил эту базу и это время (С1); опознание уже записано (check, hold)
    g.last_run_at = now
    g.updated_at = now
    settle_manual(db, now)  # в этой же транзакции: после снятия кабинет снова выдает тексты
    return True


def counts(db: Session) -> dict:
    """Для состояния: сколько строк ждут сверки после восстановления и сколько unknown ждут человека."""
    rows = db.execute(select(Publication.status, func.count()).where(Publication.restore_check.is_(True))
                      .group_by(Publication.status)).all()
    human = db.scalar(select(func.count()).select_from(Publication).where(Publication.status == "unknown",
                                                                         Publication.needs_human.is_(True)))
    return {"restore_check": {s: n for s, n in rows}, "unknown_needs_human": human}
