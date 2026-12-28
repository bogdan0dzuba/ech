"""Формат статей ждет команду (Issue #1020): очередь для «Ждет решения» и оповещение команде.

Клиенту с доступом к репозиторию сайта кабинет пишет «Формат проверяет команда Echo AI» (`repo_access.format_wait` ==
"team" в состоянии `no_format`). Здесь тот же отбор по всем клиентам: пока команда не подтвердит формат, статьи клиента
не выходят. Клиент с остановленным обслуживанием (`service_hold`) не показывается: его репозиторий мы не читаем.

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

from echo_api import alerts, client_overview, domain_moves, hidden_projects, repo_access, service_hold, tg_format
from echo_api.collect_run import run_lock
from echo_api.config import get_settings
from echo_api.models import Client, PlatformAuditLog, RepoAccess, Site, now
from echo_api.search_problems import _site_name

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
    "no_format": ("Сервер не составил формат", "Вписать формат самим"),
    "deploy_on_any_branch": ("Сайт собирается из любой ветки", "Попросить собирать только основную ветку"),
    "no_deploy_workflow": ("Не нашли сборку сайта", "Проверить, обновится ли сайт после слияния"),
    "url_unconfirmed": ("Адрес статьи не проверен", "Сверить адрес с живой статьей"),
    "soft_404": ("Сайт открывает страницу на любой адрес", "Сверить адрес с живой статьей"),
    "unfilled_keys": ("В статьях есть поля, которые мы не заполняем", "Дописать их, если сайт требует"),
}
OTHER = ("Есть другие замечания", "Прочитать их в карточке")


@dataclass(frozen=True)
class Waiting:
    client: Client
    row: RepoAccess
    site_url: str
    key: str

    @property
    def reasons(self) -> list[str]:
        prop = self.row.format_proposal
        return list(prop.get("reasons") or []) if isinstance(prop, dict) else [UNFIT]

    @property
    def since(self) -> datetime:
        return self.row.format_proposed_at or self.row.updated_at


def _key(row: RepoAccess, site: Site) -> str | None:
    """О чем спрашиваем команду: отпечаток предложения либо формата, который не подходит к сайту. None: вопроса нет
    (в том числе после отключения: оно стирает и формат, и предложение)."""
    if row.format_confirmed_at is None:
        return repo_access.proposal_hash(row.format_proposal)
    if repo_access.format_fits(row, site):
        return None
    raw = json.dumps([row.format, site.url], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def _rows(db: Session):
    return db.execute(select(Client, RepoAccess, Site).join(RepoAccess, RepoAccess.client_id == Client.id)
                      .join(Site, Site.client_id == Client.id)
                      .order_by(RepoAccess.format_proposed_at, Client.id)).all()


def _waiting(client: Client, row: RepoAccess, site: Site) -> Waiting | None:
    if repo_access.state_of(row, site) != "no_format" or repo_access.format_wait(row) != "team":
        return None
    key = _key(row, site)
    return Waiting(client, row, site.url, key) if key is not None else None


def waiting(db: Session) -> list[Waiting]:
    """Клиенты, чей формат ждет команду, самые давние сверху."""
    held = set(db.scalars(service_hold.held_ids(service_hold.LIGHT)))
    found = [_waiting(*r) for r in _rows(db) if r[0].id not in held]
    return sorted((w for w in found if w is not None), key=lambda w: (w.since, str(w.client.id)))


def queue(db: Session, limit: int) -> list[dict]:
    """Строки для «Ждет решения»."""
    return [{"client_id": str(w.client.id), "client_name": w.client.name, "site_url": w.site_url, "repo": w.row.repo,
             "reasons": w.reasons, "has_format": bool((w.row.format_proposal or {}).get("format")),
             "since": w.since.isoformat()} for w in waiting(db)[:limit]]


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


def _told(db: Session) -> dict[str, str]:
    """{id клиента: отпечаток}, о чем уже сказали и что еще не закрыто."""
    out: dict[str, str] = {}
    for action, obj, detail in db.execute(select(PlatformAuditLog.action, PlatformAuditLog.object_id,
                                                 PlatformAuditLog.detail).where(
            PlatformAuditLog.action.in_((ALERT, DONE))).order_by(PlatformAuditLog.id)):
        if action == ALERT:
            out[obj] = (detail or {}).get("key") or ""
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
            asked = {str(c.id) for c, row, site in _rows(db) if _key(row, site) is not None}
            for cid in told.keys() - asked:
                _log(db, DONE, cid, at)
                counts["done"] += 1
            db.commit()
            # чат команды общий: скрытые, тестовые и убранные в архив проекты в него не идут
            silent = client_overview.not_client_ids(db) | hidden_projects.ids(db) | set(domain_moves.unissued_ids(db))
            items = waiting(db)
            counts["waiting"] = len(items)
            fresh = [Note(w.client.id, _site_name(w.site_url, w.client.slug), words(w.reasons), w.key)
                     for w in items if w.client.id not in silent and told.get(str(w.client.id)) != w.key]
            db.rollback()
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
