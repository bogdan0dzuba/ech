"""Формат статей ждет команду (Issue #1020): очередь для «Ждет решения» и оповещение команде.

Клиенту с доступом к репозиторию сайта кабинет пишет «Формат проверяет команда Echo AI» (`repo_access.format_wait` ==
"team" в состоянии `no_format`). Здесь тот же отбор по всем клиентам: пока команда не подтвердит формат, статьи клиента
не выходят. Клиент с остановленным обслуживанием (`service_hold`) не показывается: его репозиторий мы не читаем. Не
показывается и тот, у кого статьи держит не формат, а другое (`publishing/live.py`, `site_target`: ответ «на поддомене»
или «блога нет», действует другой канал): кабинет клиенту называет ту же причину (Issue #1802).

Одно сообщение на предложение: отпечаток того, о чем сказали (`_key`), лежит в журнале платформы (`repo.format_alert`,
object_id = id клиента), новых таблиц нет, как у `client_stall`. То же предложение, составленное заново, второго
сообщения не дает. Вопрос закрыт (формат подтвержден, доступ отключен): `repo.format_alert_done`, и если тот же вопрос
встанет снова, команда узнает о нем снова. Запись о сообщении появляется только после доставки: сбой Telegram или нет
чата, повтор следующим проходом. Напоминание через сутки присылает `client_stall` (шаг «Подтвердить формат статей»).

В сообщении адрес сайта, причины нашими словами и ссылка на карточку: без названий клиентов, имен и репозиториев
(Telegram зарубежный сервис; правило `alerts`). Запускается проходом `echo-notify` раз в 5 минут.
"""
import hashlib
import json
import logging
import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

# service_package грузим раньше publishing.live: иначе первый импорт модуля падает на круге импортов (Issue #1834)
from echo_api import (
    alerts,
    client_overview,
    domain_moves,
    hidden_projects,
    repo_access,
    service_hold,
    service_package,  # noqa: F401
    tg_format,
)
from echo_api.collect_run import run_lock
from echo_api.config import get_settings
from echo_api.models import Client, PlatformAuditLog, RepoAccess, Site, now
from echo_api.publishing.live import site_target
from echo_api.search_problems import site_name

log = logging.getLogger("echo_api.format_requests")

ALERT, DONE = "repo.format_alert", "repo.format_alert_done"
LOCK_KEY = 1020_001
UNFIT = "format_unfit"  # формат подтвержден, но к нынешнему сайту не подходит: предложения при этом нет
REASONS_IN_TABLE = 4
# код предложения (repo_detect, proposal_confidence): что не сошлось, что сделать. Порядок задает порядок строк
WORDS = {
    UNFIT: ("Подтвержденный формат не подходит к адресу сайта", "Прочитать репозиторий заново и подтвердить формат"),
    "contract_invalid": ("Файл .echo-ai.json с ошибкой", "Попросить поправить файл или вписать формат самим"),
    "contract_fields_mismatch": ("Поля статей не совпадают с .echo-ai.json", "Сверить поля с готовой статьей"),
    "contract_dir_missing": ("Каталога из .echo-ai.json нет в репозитории", "Уточнить каталог статей"),
    "contract_html_unverified": ("Сайт не на Astro, статьи в HTML", "Проверить пробным файлом"),
    "not_astro": ("Сайт не на Astro", "Вписать формат самим"),
    "no_collection": ("Не нашли каталог статей", "Вписать формат самим"),
    "mdx_majority": ("Статьи в формате MDX", "Вписать формат самим"),
    "no_frontmatter": ("У статей нет шапки", "Вписать формат самим"),
    "no_title_key": ("В статьях нет поля заголовка", "Вписать формат самим"),
    "no_date_key": ("В статьях нет поля даты", "Дописать поле даты, если сайт требует"),
    "no_format": ("Сервер не составил формат", "Вписать формат самим"),
    "deploy_on_any_branch": ("Сайт собирается из любой ветки", "Попросить собирать только основную ветку"),
    "no_deploy_workflow": ("Не нашли сборку сайта", "Проверить, обновится ли сайт после слияния"),
    "url_unconfirmed": ("Адрес статьи не проверен", "Сверить адрес с живой статьей"),
    "soft_404": ("Сайт открывает страницу на любой адрес", "Сверить адрес с живой статьей"),
    "unfilled_keys": ("В статьях есть поля, которые мы не заполняем", "Дописать их, если сайт требует"),
    "source_unknown": ("Неясно, откуда взят формат", "Прочитать репозиторий заново"),
}
OTHER = ("Есть другие замечания", "Прочитать их в карточке")


@dataclass(frozen=True)
class Waiting:
    client: Client
    row: RepoAccess
    site_url: str
    key: str
    reasons: list[str]
    since: datetime
    has_format: bool


def _key(row: RepoAccess, site: Site) -> str | None:
    """О чем спрашиваем команду: отпечаток предложения либо формата, который не подходит к сайту. None: вопроса нет.
    Предложения без формата различаются причинами: другая причина значит другое дело для команды."""
    if row.status == "revoked":
        return None
    if row.format_confirmed_at is None:
        prop, mark = row.format_proposal, repo_access.proposal_hash(row.format_proposal)
        if prop is None or mark is None or prop.get("format") is not None:
            return mark
        return hashlib.sha256(json.dumps([mark, sorted(prop.get("reasons") or [])]).encode()).hexdigest()[:16]
    if repo_access.format_fits(row, site):
        return None
    raw = json.dumps([row.format, site.url], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def _rows(db: Session):
    return db.execute(select(Client, RepoAccess, Site).join(RepoAccess, RepoAccess.client_id == Client.id)
                      .join(Site, Site.client_id == Client.id)
                      .order_by(RepoAccess.format_proposed_at, Client.id)).all()


def _waiting(db: Session, client: Client, row: RepoAccess, site: Site, told: dict) -> Waiting | None:
    status = repo_access.state_of(row, site)
    if status != "no_format" or repo_access.format_wait(row) != "team":
        return None
    key = _key(row, site)
    # статьи держит не формат: подтверждать нечего. Вопрос при этом не закрыт, второго сообщения о нем не будет
    if key is None or site_target(db, client.id)["reason"] != "format_pending":
        return None
    # время предложения обновляет каждое изучение и проверка: о том же вопросе ждут с первого сообщения о нем
    since = row.format_proposed_at or row.updated_at
    said, at = told.get(str(client.id), (None, None))
    prop = row.format_proposal if row.format_confirmed_at is None else None
    offered = repo_access.offered_proposal(row, status)
    return Waiting(client, row, site.url, key, list(prop.get("reasons") or []) if prop else [UNFIT],
                   min(since, at) if said == key else since, bool(offered and offered.get("format")))


@dataclass(frozen=True)
class Look:
    waiting: list[Waiting]  # самые давние сверху
    open: set[str]  # id клиентов, чей вопрос не закрыт (и тех, кого не удалось разобрать)
    failed: int


def look(db: Session, told: dict) -> Look:
    """Все клиенты с доступом к репозиторию. Кривая строка одного не прячет остальных."""
    held = set(db.scalars(service_hold.held_ids(service_hold.LIGHT)))
    found, still, failed = [], set(), 0
    for client, row, site in _rows(db):
        try:
            if _key(row, site) is not None:
                still.add(str(client.id))
            item = _waiting(db, client, row, site, told) if client.id not in held else None
        except Exception as e:  # noqa: BLE001 - только тип, без текста: в нем бывает адрес
            log.error("Формат статей: строка клиента не разобрана (%s)", type(e).__name__)
            still.add(str(client.id))
            failed += 1
            continue
        if item is not None:
            found.append(item)
    return Look(sorted(found, key=lambda w: (w.since, str(w.client.id))), still, failed)


def queue(db: Session, limit: int) -> list[dict]:
    """Строки для «Ждет решения»."""
    return [{"client_id": str(w.client.id), "client_name": w.client.name, "site_url": w.site_url, "repo": w.row.repo,
             "reasons": w.reasons, "has_format": w.has_format, "since": w.since.isoformat()}
            for w in look(db, _told(db)).waiting[:limit]]


HEAD = "Формат статей ждет нашего решения"
FOOT = "Пока формат не подтвержден, статьи на эти сайты не выходят. Одно сообщение на предложение."


@dataclass(frozen=True)
class Note:
    client_id: uuid.UUID
    site: str
    rows: list[tuple[str, str]]
    key: str

    @property
    def link(self) -> str | None:
        origin = get_settings().app_origin.rstrip("/")
        return "%s/admin/clients/%s/format" % (origin, self.client_id) if origin.startswith("https://") else None


def words(reasons: list[str]) -> list[tuple[str, str]]:
    """Строки таблицы по кодам: важные первыми, незнакомые коды одной строкой."""
    known = [WORDS[c] for c in WORDS if c in reasons]
    if len(known) > REASONS_IN_TABLE or any(c not in WORDS for c in reasons) or not known:
        known = known[:REASONS_IN_TABLE] + [OTHER]
    return known


def message(items: list[Note]) -> tg_format.Alert:
    esc = tg_format.esc
    plain, rich = [HEAD], ["<h3>%s</h3>" % esc(HEAD)]
    for x in items:
        plain += ["", x.site, *("- %s. %s." % r for r in x.rows)]
        rich += ["<h4>%s</h4>" % esc(x.site), tg_format.table(["Что не сошлось", "Что сделать"], x.rows)]
        if x.link is not None:
            plain.append("Открыть: " + x.link)
            rich.append('<p><a href="%s">Проверить формат %s</a></p>' % (esc(x.link), esc(x.site)))
    return tg_format.Alert("\n".join([*plain, "", FOOT]), "".join(rich) + "<footer>%s</footer>" % esc(FOOT))


def _batches(items: list[Note]) -> list[list[Note]]:
    out: list[list[Note]] = []
    for item in items:
        if not out or len(message([*out[-1], item])) > alerts.MAX_TEXT:
            out.append([])
        out[-1].append(item)
    return out


def _told(db: Session) -> dict[str, tuple[str, datetime]]:
    """{id клиента: (отпечаток, когда сказали)}: о чем уже сказали и что еще не закрыто."""
    out: dict[str, tuple[str, datetime]] = {}
    for action, obj, detail, at in db.execute(select(
            PlatformAuditLog.action, PlatformAuditLog.object_id, PlatformAuditLog.detail,
            PlatformAuditLog.created_at).where(
            PlatformAuditLog.action.in_((ALERT, DONE))).order_by(PlatformAuditLog.id)):
        if action == ALERT:
            out[obj] = ((detail or {}).get("key") or "", at)
        else:
            out.pop(obj, None)
    return out


def _log(db: Session, action: str, client_id, at: datetime, **detail) -> None:
    db.add(PlatformAuditLog(actor_user_id=None, actor_role="system", action=action, object_id=str(client_id),
                            detail=detail, created_at=at))


def run(factory, notify=alerts.send, at: datetime | None = None,
        ready=lambda: bool(alerts.resolve_chat())) -> Counter:
    """Проход: закрыть решенные вопросы и сказать команде о новых."""
    at = at or now()
    counts: Counter = Counter()
    with run_lock(factory, LOCK_KEY) as got:
        if not got:
            return Counter(busy=1)
        with factory() as db:
            told = _told(db)
            now_ = look(db, told)
            if now_.failed:
                counts["client_failed"] = now_.failed
            for cid in told.keys() - now_.open:
                _log(db, DONE, cid, at)
                counts["done"] += 1
            # чат команды общий: скрытые, тестовые и убранные в архив проекты в него не идут
            silent = client_overview.not_client_ids(db) | hidden_projects.ids(db) | set(domain_moves.unissued_ids(db))
            counts["waiting"] = len(now_.waiting)
            fresh = [Note(w.client.id, site_name(w.site_url, w.client.slug), words(w.reasons), w.key)
                     for w in now_.waiting
                     if w.client.id not in silent and told.get(str(w.client.id), ("",))[0] != w.key]
            db.commit()
        if not fresh:
            return counts
        if not ready():
            counts["no_chat"] = len(fresh)
            return counts
        for batch in _batches(fresh):
            if not notify(message(batch)):
                counts["send_failed"] += len(batch)
                break
            with factory() as db:
                for x in batch:
                    _log(db, ALERT, x.client_id, at, key=x.key)
                db.commit()
            counts["sent"] += len(batch)
    return counts
