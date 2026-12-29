"""«О компании»: служба черновика, подтверждения и предложений (docs/COMPANY-PROFILE.md, разделы 3, 5, 6.4, 7.5, 8.2,
8.3; решение 935, пакет П2).

Что делает:
- `begin_run` и `after_crawl`: запуск извлечения в том же обходе, что первая диагностика (`site_plan_service.run_job`),
  только для клиента с `config.enabled_for`. Сбой здесь план оптимизации не роняет: функции не бросают исключений.
- хранение: три последних запуска на клиента и хост (старые удаляются вместе с фактами); элементы черновика и
  предложения хранят снимок источника, поэтому «Откуда» не пропадает с запуском;
- наложение фактов на черновик в фоне без `version_conflict` у клиента: меняются только нетронутые клиентом элементы,
  `version` растет; после первого подтверждения (и в полях с прежней анкетой) факты идут только предложениями;
- `patch` (автосохранение): анкету не трогает, `brief_sha` не меняется;
- `confirm` и `decide`: одна транзакция, порядок блокировок «черновик, затем анкета» (тот же у `PUT /api/brief`),
  анкета пишется `brief.apply` без своего commit, журнал подтверждений и журнал действий клиента без значений, один
  commit. Подтверждаются только поля из `seen` и элементы с `added_version <= seen_version`.

Права (`editor`, поддержка не пишет) и выключатель проверяет слой маршрутов (`company_profile_routes`).
"""
import hashlib
import importlib.util
import json
import logging
import sys
import uuid
from datetime import timedelta
from urllib.parse import urlsplit

from sqlalchemy import delete, func, select, tuple_, update
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import brief as brief_mod
from echo_api import company_draft as cd
from echo_api import config, service_hold, work_access
from echo_api.database import session_factory
from echo_api.db_locks import client_first, person_first
from echo_api.models import (
    AuditLog,
    Brief,
    Client,
    CompanyProfileChange,
    CompanyProfileConfirm,
    CompanyProfileDraft,
    CompanyProfileFact,
    CompanyProfileRun,
    Site,
    SitePlan,
    now,
)
from echo_api.yandex_api import host_of

log = logging.getLogger("echo_api.company_profile")

KEEP_RUNS = 3  # запусков на клиента и хост
REUSE_DAYS = 7  # свежий запуск того же хоста переиспользуется (новый обход только кнопкой)
RETRY_UNAVAILABLE = timedelta(hours=6)  # сбой извлечения повторяется сам не чаще; если не удалась сама проверка
# сайта, повтор ведет ее расписание (site_plan_service._profile_due, решение 1518)
STALE = timedelta(seconds=720)  # как site_plan_service.STALE_SECONDS: дольше запуск считается оборванным
RUNNING = ("queued", "running")
FINISHED_OK = ("done", "partial")

REASON_TEXT = {
    # экран сам добавляет «Сайт не открылся» и «Ответьте на вопросы» (companyForm.ts)
    "probe_failed": "Не смогли прочитать страницы сайта",
    "crawl_busy": "Сайт сейчас проверяется другим запуском",
    "script_site": "Сайт показывает текст только после загрузки в браузере, мы прочитали мало. Ответьте на вопросы "
                   "ниже",
    "limit": "Прочитали не все страницы: сайт большой или отвечал медленно. Остальное можно дополнить вручную",
    "blocked": "Сайт перестал отвечать на наши запросы, прочитали не все страницы",
    "service_hold": "Работа по проекту приостановлена",
    "no_extractor": "Изучение сайта еще не включено, заполните сведения вручную",
    "internal": "Не удалось изучить сайт",
    "interrupted": "Изучение сайта прервалось",
}


class ServiceError(Exception):
    """Ответ маршрута: status, тело."""

    def __init__(self, status: int, body: dict, stale=None):
        super().__init__(body.get("error"))
        self.status, self.body, self.stale = status, body, stale


# ---------------------------------------------------------------- сайт и хост

def site_of(db: Session, client_id) -> Site | None:
    return db.scalar(select(Site).where(Site.client_id == client_id))


def host_key(url: str | None) -> str:
    return host_of(url or "")


def origin_of(url: str | None) -> str:
    """Схема и хост сайта для адреса «Откуда»: строится из сохраненного адреса сайта, а не из текста страницы."""
    raw = (url or "").strip()
    try:
        parts = urlsplit(raw if "//" in raw else "https://" + raw)
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return ""
    return "%s://%s" % (parts.scheme, parts.hostname)


def _iso(value):
    return value.isoformat() if value is not None else None


def _latest_run(db: Session, client_id, host: str) -> CompanyProfileRun | None:
    return db.scalar(select(CompanyProfileRun).where(CompanyProfileRun.client_id == client_id,
                                                     CompanyProfileRun.host == host)
                     .order_by(CompanyProfileRun.started_at.desc(), CompanyProfileRun.id.desc()).limit(1))


def _effective_status(run: CompanyProfileRun | None, at=None) -> str:
    if run is None:
        return "not_started"
    if run.status in RUNNING and run.started_at < (at or now()) - STALE:
        return "failed"  # служба перезапускалась: запуск оборван
    return run.status


# ---------------------------------------------------------------- запуск в обходе первой диагностики

def needs_run(db: Session, client_id, site: Site | None) -> bool:
    """Расширение условия «ожидает» первой диагностики (раздел 3): клиент с включенным выключателем, у которого нет
    запуска извлечения для текущего хоста сайта (или прошлый не удался и прошло RETRY_UNAVAILABLE). Самозапуск еще
    смотрит на итог проверки сайта: site_plan_service._profile_due."""
    if site is None or not config.enabled_for(client_id):
        return False
    if service_hold.service_hold(db, client_id) is not None:
        return False
    run = _latest_run(db, client_id, host_key(site.url))
    status = _effective_status(run)
    if status == "not_started":
        return True
    if status in ("unavailable", "failed"):
        return (run.finished_at or run.started_at) < now() - RETRY_UNAVAILABLE
    if status == "skipped" and run.reason == "no_extractor":
        return extractor_ready()  # клиент, включенный до выката П1, получает изучение сайта после выката
    return _rules_grew(db, client_id, run)


def _rules_grew(db: Session, client_id, run: CompanyProfileRun | None) -> bool:
    """Прежние правила не нашли на сайте обязательное или сведения самой компании (опыт, факты), а с тех пор вышли
    новые: один повтор на версию правил. Полный черновик ради новой версии не пересобираем (решение 1184, п. 1). В
    подтвержденный придут только предложения."""
    if run is None or run.status not in FINISHED_OK or run.extractor_version >= _extractor_version():
        return False
    draft = db.get(CompanyProfileDraft, client_id)
    if draft is None or draft.host != run.host:
        return False
    if draft.confirmed_at is not None:
        row = db.get(Brief, client_id)
        return row is not None and not brief_mod.has_own_facts(row.data)
    own = cd.render(draft.data, draft.answers or {}, fields=brief_mod.OWN_FACTS)
    return bool(cd.required_missing(draft.data, draft.answers)) or not brief_mod.has_own_facts(own)


# ---------------------------------------------------------------- черновик глазами команды и кабинета

DRAFT_STATES = ("ready", "gaps", "pending", "unread", "none")


def draft_state(db: Session, client_id) -> dict | None:
    """Что с черновиком у клиента, чья анкета не заполнена: {"state", "missing"}. None: «О компании» выключено или сайта
    нет. ready: обязательное собрано, осталось подтвердить; gaps: собрано не все, `missing` называет поля; pending:
    сайт изучается или вот-вот начнет; unread: сайт не открылся, черновику взяться неоткуда; none: сайт прочитан, а
    обязательных сведений в нем нет, или изучение не удалось. Только чтение."""
    site = site_of(db, client_id)
    return draft_states(db, [site]).get(client_id) if site is not None else None


def draft_states(db: Session, sites: list[Site]) -> dict:
    """То же для списка сайтов одним проходом: число запросов не растет с числом проектов (`sites_overview`)."""
    hosts = {s.client_id: host_key(s.url) for s in sites if config.enabled_for(s.client_id)}
    if not hosts:
        return {}
    drafts = {d.client_id: d for d in db.scalars(select(CompanyProfileDraft)
                                                 .where(CompanyProfileDraft.client_id.in_(list(hosts))))}
    runs = {r.client_id: r for r in db.scalars(
        select(CompanyProfileRun).where(tuple_(CompanyProfileRun.client_id, CompanyProfileRun.host)
                                        .in_(list(hosts.items())))
        .ext(distinct_on(CompanyProfileRun.client_id))
        .order_by(CompanyProfileRun.client_id, CompanyProfileRun.started_at.desc(), CompanyProfileRun.id.desc()))}
    new = [s for s in sites if s.client_id in hosts and s.client_id not in runs]
    closed = _closed(db, new)
    starting = _start_themselves(db, [s.client_id for s in new if s.client_id not in closed])
    return {cid: _draft_view(drafts.get(cid), host,
                             "unavailable" if cid in closed else _effective_status(runs.get(cid)), cid in starting)
            for cid, host in hosts.items()}


def _draft_view(draft: CompanyProfileDraft | None, host: str, status: str, starting: bool) -> dict:
    missing = list(cd.REQUIRED)
    if draft is not None and draft.host == host:
        missing = cd.required_missing(draft.data, draft.answers)
        if not missing:
            return {"state": "ready", "missing": []}
    if status in RUNNING or starting:
        return {"state": "pending", "missing": missing}
    if len(missing) < len(cd.REQUIRED):
        return {"state": "gaps", "missing": missing}
    return {"state": "unread" if status == "unavailable" else "none", "missing": missing}


def _closed(db: Session, sites: list[Site]) -> set:
    """Чья проверка сайта закончилась «нет данных», а изучения еще не было: сведения пойдут за проверкой, когда сайт
    откроется (решение 1518). До того «собираем» было бы неправдой."""
    from echo_api import site_plan_service as plan_svc  # он сам импортирует этот модуль

    urls = {s.client_id: s.url for s in sites}
    if not urls:
        return set()
    return {row.client_id for row in db.scalars(select(SitePlan).where(SitePlan.client_id.in_(list(urls))))
            if row.site_url == urls[row.client_id]
            and plan_svc.failed_result(plan_svc.own_result(row.result, row.site_url))}


def _start_themselves(db: Session, ids: list) -> set:
    """Чей сайт сервер начнет изучать сам: иначе «собираем» обещало бы то, чего не будет. Те же условия, что у досылки:
    она включена, проект не остановлен, проверка сайта ему разрешена."""
    from echo_api import site_plan_service as plan_svc

    if not ids or not plan_svc.sweep_enabled(config.get_settings()):
        return set()
    held = set(db.scalars(select(Client.id).where(Client.id.in_(ids), service_hold.hold_clause())))
    return {cid for cid in ids if cid not in held
            and (not work_access.enforcing() or work_access.allows(db, cid, "diagnostics"))}


def extractor_ready() -> bool:
    """Модуль извлечения П1 есть в выкате. Без него повторный запуск снова закончится no_extractor: не запускаем."""
    try:
        return importlib.util.find_spec("echo_api.company_extract") is not None
    except (ImportError, ValueError):
        return False


def begin_run(db: Session, client_id, site: Site, trigger: str, requested_by=None) -> uuid.UUID | None:
    """Запись запуска до обхода (status queued), если клиент в выключателе. Свежий запуск того же хоста (моложе
    REUSE_DAYS) переиспользуется при автозапуске: новый обход только кнопкой (trigger refresh). Не бросает: сбой здесь
    не мешает плану оптимизации."""
    try:
        if not config.enabled_for(client_id):
            return None
        host = host_key(site.url)
        if not host or service_hold.service_hold(db, client_id) is not None:
            return None
        if trigger != "refresh":
            last = _latest_run(db, client_id, host)  # то же условие, что needs_run: после неудачи свежий done не мешает
            if (last is not None and last.status in FINISHED_OK
                    and last.started_at > now() - timedelta(days=REUSE_DAYS) and not _rules_grew(db, client_id, last)):
                return None
        run = CompanyProfileRun(client_id=client_id, site_id=site.id, host=host, trigger=trigger,
                                requested_by=requested_by, status="queued", started_at=now())
        db.add(run)
        db.commit()
        return run.id
    except Exception:  # noqa: BLE001 - извлечение необязательно для плана
        db.rollback()
        log.warning("«О компании»: запуск не записан (%s)", type(sys.exc_info()[1]).__name__)
        return None


def mark_running(run_id) -> None:
    try:
        with session_factory()() as db:
            run = db.get(CompanyProfileRun, run_id)
            if run is not None and run.status == "queued":
                run.status, run.started_at = "running", now()
                db.commit()
    except Exception:  # noqa: BLE001
        log.warning("«О компании»: статус запуска не обновлен (%s)", type(sys.exc_info()[1]).__name__)


def finish(run_id, status: str, reason: str | None = None) -> None:
    """Закончить запуск без фактов (сайт не открылся, сбой). Не бросает."""
    try:
        with session_factory()() as db:
            run = db.get(CompanyProfileRun, run_id)
            if run is not None and run.status in RUNNING:
                run.status, run.reason, run.finished_at = status, reason, now()
                db.commit()
    except Exception:  # noqa: BLE001
        log.warning("«О компании»: запуск не закрыт (%s)", type(sys.exc_info()[1]).__name__)


def _default_extract(pages, probe):
    from echo_api import company_extract  # пакет П1; без него запуск закрывается no_extractor

    return company_extract.extract(pages, probe)


def _captures(crawl) -> list:
    if not isinstance(crawl, dict):
        return []
    caps = crawl.get("captures")
    if isinstance(caps, list):
        return [c for c in caps if isinstance(c, dict)]
    pages = crawl.get("pages") or []
    return [p["capture"] for p in pages if isinstance(p, dict) and isinstance(p.get("capture"), dict)]


def after_crawl(client_id, run_id, probe, crawl, tools=None) -> None:
    """Извлечение после обхода первой диагностики (вызов из site_plan_service.run_job). Не бросает исключений: сбой
    закрывает запуск статусом failed, план оптимизации уже сохранен."""
    if run_id is None:
        return
    try:
        if not isinstance(probe, dict) or probe.get("status") != "ok":
            finish(run_id, "unavailable", "probe_failed")
            return
        if not isinstance(crawl, dict) or crawl.get("status") != "ok":
            reason = "crawl_busy" if isinstance(crawl, dict) and "другим запуском" in str(crawl.get("reason")) else \
                "probe_failed"
            finish(run_id, "unavailable" if reason == "probe_failed" else "failed", reason)
            return
        captures = _captures(crawl)
        extract = getattr(tools, "extract", None) or _default_extract
        try:
            result = extract(captures, probe)
        except ImportError:
            finish(run_id, "skipped", "no_extractor")
            return
        if not isinstance(result, dict):
            raise ValueError("extract")
        stop = crawl.get("stop")
        if result.get("script_site"):
            reason = "script_site"
        elif stop in ("errors", "limited"):
            reason = "blocked"  # остановка на 403/429 или серии ошибок
        else:
            reason = "limit" if stop else None  # cap, budget, delay: предел страниц или времени
        status = "partial" if reason else "done"
        pages_read = sum(1 for p in crawl.get("pages") or [] if isinstance(p, dict) and p.get("status") == 200)
        paths = {c.get("path") for c in captures if isinstance(c.get("path"), str)}
        with session_factory()() as db:
            store_result(db, client_id, run_id, list(result.get("facts") or []), status, reason, pages_read,
                         len(captures), paths, result.get("dropped"))
    except Exception:  # noqa: BLE001 - причину наружу не отдаем, в журнал только тип
        log.warning("«О компании»: извлечение не записано (%s)", type(sys.exc_info()[1]).__name__)
        finish(run_id, "failed", "internal")


def store_result(db: Session, client_id, run_id, facts: list, status: str, reason: str | None, pages_read: int,
                 pages_planned: int, paths: set, dropped: dict | None = None) -> None:
    """Записать факты запуска, удалить старые запуски сверх KEEP_RUNS и наложить факты на черновик (или создать
    предложения) одной транзакцией. Черновик блокируется FOR UPDATE: с правкой клиента это последовательно."""
    run = db.get(CompanyProfileRun, run_id)
    if run is None or run.client_id != client_id or run.status not in RUNNING:
        return
    stored = []
    at = now()
    for raw in facts[:cd.MAX_FACTS]:
        fact = cd.clean_fact(raw)
        if fact is None:
            continue
        row = CompanyProfileFact(run_id=run.id, client_id=client_id, field=fact["field"], kind=fact["kind"] or "-",
                                 value=fact["value"], quote="\n".join(fact["quotes"])[:700] or fact["value"][:300],
                                 page_path=fact["page_path"], page_title=fact["page_title"],
                                 rule=fact["rule"] or "-", sensitive=fact["sensitive"],
                                 group_key=(fact["group_key"] or None) and fact["group_key"][:200], captured_at=at)
        db.add(row)
        db.flush()
        stored.append({**raw, **fact, "id": str(row.id), "captured_at": at.isoformat()})
    run.status, run.reason, run.finished_at = status, reason, now()
    run.pages_read, run.pages_planned, run.facts_count = pages_read, pages_planned, len(stored)
    run.extractor_version = _extractor_version()
    run.dropped = _counts(dropped)
    old = db.scalars(select(CompanyProfileRun.id).where(CompanyProfileRun.client_id == client_id,
                                                        CompanyProfileRun.host == run.host)
                     .order_by(CompanyProfileRun.started_at.desc(), CompanyProfileRun.id.desc())
                     .offset(KEEP_RUNS)).all()
    if old:
        db.execute(delete(CompanyProfileRun).where(CompanyProfileRun.id.in_(old)))
    merge_facts(db, client_id, run, stored, paths)
    db.commit()


def _counts(dropped) -> dict | None:
    """Только известные причины и числа: текст сайта в эту колонку не попадает."""
    if not isinstance(dropped, dict):
        return None
    return {k: v for k, v in dropped.items() if k in ("pii", "injection", "long") and type(v) is int and v >= 0}


def _extractor_version() -> int:
    try:
        from echo_api import company_extract

        return int(getattr(company_extract, "EXTRACTOR_VERSION", 0))
    except ImportError:
        return 0


def _lock_draft(db: Session, client_id) -> CompanyProfileDraft | None:
    return db.scalar(select(CompanyProfileDraft).where(CompanyProfileDraft.client_id == client_id).with_for_update()
                     .execution_options(populate_existing=True))


def _brief_data(db: Session, client_id) -> dict:
    row = db.get(Brief, client_id)
    return dict(row.data or {}) if row is not None else {}


def merge_facts(db: Session, client_id, run: CompanyProfileRun, facts: list, paths: set) -> None:
    """Черновик другого хоста или его нет: новый черновик из анкеты и фактов. Тот же хост: факты накладываются на поля
    без подтвержденного значения, а к подтвержденным (и ко всем после первого подтверждения) идут предложениями."""
    draft = _lock_draft(db, client_id)
    site = db.get(Site, run.site_id)
    origin = origin_of(site.url if site else "")
    brief_data = _brief_data(db, client_id)
    if draft is None or draft.host != run.host:
        version = (draft.version + 1) if draft is not None else 1
        data = cd.build(facts, brief_data, None, {}, version=version, host=run.host, origin=origin)
        if draft is None:
            draft = CompanyProfileDraft(client_id=client_id, host=run.host, version=version, data=data, answers={},
                                        base=cd.base_of(brief_data), updated_at=now())
            try:
                with db.begin_nested():  # клиент мог записать первую строку одновременно: тогда накладываем на нее
                    db.add(draft)
                    db.flush()
            except IntegrityError:
                return merge_facts(db, client_id, run, facts, paths)
        else:
            draft.host, draft.version, draft.data, draft.answers = run.host, version, data, {}
            draft.base, draft.updated_at, draft.confirmed_at, draft.confirmed_by = cd.base_of(brief_data), now(), \
                None, None
        db.flush()
        _propose(db, client_id, run, draft, facts, paths, cd.confirmed_fields(data, False))
        return
    proposal_fields = cd.confirmed_fields(draft.data, draft.confirmed_at is not None)
    if len(proposal_fields) < len(cd.PROFILE_FIELDS):
        skip = set(proposal_fields)
        if run.trigger != "refresh":  # повтор сервера, а не человека: прочитал меньше прежнего, собранное не стираем
            skip |= set(cd.PROFILE_FIELDS) - {f["field"] for f in facts}
        data, changed = cd.overlay(draft.data, facts, draft.version + 1, skip_fields=skip)
        if changed:
            data["origin"] = origin or data.get("origin", "")
            draft.data, draft.version, draft.updated_at = data, draft.version + 1, now()
    _propose(db, client_id, run, draft, facts, paths, proposal_fields)


def _propose(db: Session, client_id, run, draft, facts, paths, fields) -> None:
    if not fields:
        return
    rows = db.scalars(select(CompanyProfileChange).where(CompanyProfileChange.client_id == client_id,
                                                         CompanyProfileChange.status.in_(("pending", "rejected")))
                      ).all()
    sig = {r.id: cd.change_signature(r.field, r.action, r.item_id, r.new_text or r.old_text) for r in rows}
    rejected = {sig[r.id] for r in rows if r.status == "rejected"}
    pending = {sig[r.id]: r for r in rows if r.status == "pending"}
    changes = cd.diff(draft.data, facts, paths, fields=fields, rejected=frozenset(rejected))
    fresh = set()
    for change in changes:
        s = cd.change_signature(change["field"], change["action"], change["item_id"],
                                change["new_text"] or change["old_text"])
        fresh.add(s)
        if s in pending:
            continue  # то же предложение уже ждет решения
        db.add(CompanyProfileChange(client_id=client_id, run_id=run.id, field=change["field"],
                                    action=change["action"], item_id=change["item_id"], old_text=change["old_text"],
                                    new_text=change["new_text"], sources=change["sources"], status="pending",
                                    created_at=now()))
    for s, row in pending.items():
        if s not in fresh and row.field in fields:
            row.status = "superseded"  # новый обход этого не подтвердил или предложил другое


# ---------------------------------------------------------------- вид

def _reason_text(run, status: str) -> str | None:
    if status == "failed" and run is not None and run.status in RUNNING:
        return REASON_TEXT["interrupted"]
    if run is None or not run.reason:
        return None
    return REASON_TEXT.get(run.reason, REASON_TEXT["internal"])


def _virtual(db: Session, client_id, site) -> tuple:
    """Черновик для показа без записи (GET без побочных действий): строка того же хоста или черновик из анкеты."""
    row = db.get(CompanyProfileDraft, client_id)
    host = host_key(site.url) if site else ""
    if row is not None and row.host == host:
        return row, row.data, row.answers or {}, row.version
    data = cd.start(_brief_data(db, client_id), host, origin_of(site.url if site else ""), 0)
    return row, data, {}, row.version if row is not None else 0


def view(db: Session, client_id, *, admin: bool = False) -> dict:
    """Ответ GET /api/company-profile (раздел 8.3). Ничего не пишет и не запускает."""
    site = site_of(db, client_id)
    host = host_key(site.url) if site else ""
    run = _latest_run(db, client_id, host) if host else None
    status = _effective_status(run)
    row, data, answers, version = _virtual(db, client_id, site)
    brief_now = cd.base_of(_brief_data(db, client_id))
    rendered = cd.render(data, answers)
    fields = []
    for field in cd.PROFILE_FIELDS:
        items = [cd.public_item(i) for i in data.get("fields", {}).get(field, []) if cd.visible(i)]
        fields.append({"id": field, "required": field in cd.REQUIRED, "collapsed": field in cd.COLLAPSED,
                       "items": items, "empty_text": None if items else cd.ANSWERED if rendered[field]
                       else cd.EMPTY.get(status, cd.NOT_FILLED)})
    pending = db.scalar(select(func.count()).select_from(CompanyProfileChange).where(
        CompanyProfileChange.client_id == client_id, CompanyProfileChange.status == "pending")) or 0
    unconfirmed = any(cd.visible(i) and i.get("status") != cd.CONFIRMED
                      for items in data.get("fields", {}).values() for i in items)
    out = {
        "enabled": True,
        "analysis": {"status": status, "pages_read": run.pages_read if run else 0,
                     "facts": run.facts_count if run else 0, "finished_at": _iso(run.finished_at) if run else None,
                     "reason_text": _reason_text(run, status)},
        "fields": fields,
        "questions": cd.questions(data, (), answers),
        "changes_pending": int(pending),
        "version": version,
        "saved_at": _iso(row.updated_at) if row is not None and row.host == host else None,
        "confirmed_at": _iso(row.confirmed_at) if row is not None and row.host == host else None,
        "needs_confirm": unconfirmed or any(rendered[f] != brief_now.get(f, "") for f in cd.PROFILE_FIELDS),
        "unseen": list(data.get("unseen") or []),
        "required_missing": cd.required_missing(data, answers),
    }
    if admin:
        out["admin"] = admin_view(db, client_id, host)
    return out


def admin_view(db: Session, client_id, host: str) -> dict:
    """Карточка клиента админки, вкладка «О компании» (раздел 6.6): запуски, факты с цитатами, журнал подтверждений,
    предложения, состояние облачного брифа. Значения анкеты здесь не дублируются (они в облачном брифе)."""
    runs = db.scalars(select(CompanyProfileRun).where(CompanyProfileRun.client_id == client_id)
                      .order_by(CompanyProfileRun.started_at.desc()).limit(10)).all()
    last = next((r for r in runs if r.host == host), None)
    facts = db.scalars(select(CompanyProfileFact).where(CompanyProfileFact.client_id == client_id,
                                                        CompanyProfileFact.run_id == last.id)
                       .order_by(CompanyProfileFact.field, CompanyProfileFact.captured_at)).all() if last else []
    confirms = db.scalars(select(CompanyProfileConfirm).where(CompanyProfileConfirm.client_id == client_id)
                          .order_by(CompanyProfileConfirm.confirmed_at.desc()).limit(20)).all()
    changes = db.scalars(select(CompanyProfileChange).where(CompanyProfileChange.client_id == client_id)
                         .order_by(CompanyProfileChange.created_at.desc()).limit(50)).all()
    out = {
        "runs": [{"id": str(r.id), "host": r.host, "trigger": r.trigger, "status": _effective_status(r),
                  "reason": r.reason, "reason_text": _reason_text(r, _effective_status(r)), "pages_read": r.pages_read,
                  "pages_planned": r.pages_planned, "facts": r.facts_count, "extractor_version": r.extractor_version,
                  "started_at": _iso(r.started_at), "finished_at": _iso(r.finished_at)} for r in runs],
        "facts": [{"field": f.field, "kind": f.kind, "value": f.value, "quotes": f.quote.split("\n"),
                   "page_path": f.page_path, "page_title": f.page_title, "rule": f.rule, "sensitive": f.sensitive}
                  for f in facts],
        "confirms": [{"confirmed_at": _iso(c.confirmed_at), "fields": c.fields, "brief_sha_before": c.brief_sha_before,
                      "brief_sha_after": c.brief_sha_after} for c in confirms],
        "changes": [_change_view(c) | {"status": c.status, "decided_at": _iso(c.decided_at)} for c in changes],
        "brief_public": brief_mod.public_state(db, client_id),
    }
    if last is not None and last.dropped is not None:  # нет подсчета не значит ноль
        out["dropped"] = last.dropped
    return out


def _change_view(c: CompanyProfileChange) -> dict:
    return {"id": str(c.id), "field": c.field, "action": c.action, "item_id": c.item_id, "old_text": c.old_text,
            "new_text": c.new_text,
            "sources": [{"page_title": s.get("page_title"), "quote": (s.get("quotes") or [""])[0]}
                        for s in c.sources or [] if isinstance(s, dict)]}


def changes(db: Session, client_id) -> list:
    rows = db.scalars(select(CompanyProfileChange).where(CompanyProfileChange.client_id == client_id,
                                                         CompanyProfileChange.status == "pending")
                      .order_by(CompanyProfileChange.created_at, CompanyProfileChange.id)).all()
    return [_change_view(c) for c in rows]


def source(db: Session, client_id, item_id: str) -> dict | None:
    """Источник элемента черновика из его снимка: адрес строится из сохраненного сайта клиента и пути."""
    site = site_of(db, client_id)
    _row, data, _a, _v = _virtual(db, client_id, site)
    item = cd.find_item(data, item_id)
    if item is None or not item.get("sources"):
        return None
    snap = item["sources"][0]
    origin = origin_of(site.url if site else "") or data.get("origin") or ""
    if not origin:
        return None
    return {"page_url": origin + snap.get("page_path", "/"), "page_title": snap.get("page_title"),
            "quotes": list(snap.get("quotes") or []), "captured_at": snap.get("captured_at") or ""}


# ---------------------------------------------------------------- запись клиентом

def _hold(db: Session, client_id) -> None:
    if service_hold.service_hold(db, client_id) is not None:
        raise ServiceError(409, {"error": "service_hold"})


def _draft_for_write(db: Session, client_id, user_id, version: int) -> CompanyProfileDraft:
    """Строка черновика под блокировкой для записи клиентом. Нет строки или она другого хоста: строится из анкеты
    (версия ответа GET для такого черновика: 0 или версия прежней строки). Чужая версия: 409 version_conflict."""
    site = site_of(db, client_id)
    host = host_key(site.url) if site else ""
    origin = origin_of(site.url if site else "")
    person_first(db, user_id)
    client_first(db, client_id)  # выгрузки для статей и тем берут клиента, потом анкету (Issue #1514)
    row = _lock_draft(db, client_id)
    current = row.version if row is not None else 0
    if version != current:
        raise ServiceError(409, {"error": "version_conflict"})
    if row is None or row.host != host:
        brief_data = _brief_data(db, client_id)
        data = cd.start(brief_data, host, origin, current)
        if row is None:
            row = CompanyProfileDraft(client_id=client_id, host=host, version=0, data=data, answers={},
                                      base=cd.base_of(brief_data), updated_at=now())
            try:
                with db.begin_nested():  # две первые записи из двух вкладок: вторая получает 409, а не 500
                    db.add(row)
                    db.flush()
            except IntegrityError:
                raise ServiceError(409, {"error": "version_conflict"}) from None
        else:
            row.host, row.data, row.answers, row.base = host, data, {}, cd.base_of(brief_data)
            row.confirmed_at, row.confirmed_by = None, None
    return row


def _draft_error(e: cd.DraftError) -> ServiceError:
    body = {"error": e.code}
    if e.field:
        body["field"] = e.field
    if e.limit:
        body["limit"] = e.limit
    return ServiceError(422, body)


def _new_items(data: dict, seen_version: int) -> list:
    return [{"field": f, "id": i["id"]} for f, items in data.get("fields", {}).items() for i in items
            if cd.visible(i) and i.get("status") != cd.CONFIRMED and i.get("origin") != cd.CLIENT
            and int(i.get("added_version") or 0) > seen_version]


def patch(db: Session, client_id, user_id, version: int, ops: list) -> dict:
    """Автосохранение черновика. Анкету не трогает (brief_sha не меняется). 409 version_conflict, 422 с полем."""
    try:
        _hold(db, client_id)
        row = _draft_for_write(db, client_id, user_id, version)
        try:
            data, answers, base = cd.apply_ops(row.data, row.answers, row.base, ops,
                                               brief_data=_brief_data(db, client_id))
        except cd.DraftError as e:
            raise _draft_error(e) from None
        row.data, row.answers, row.base = data, answers, base
        row.version += 1
        row.updated_at, row.updated_by = now(), user_id
        row.first_opened_at = row.first_opened_at or now()
        _supersede_outdated(db, client_id, data)  # правка или «оставить черновик» могли сменить основание карточек
        db.commit()
        return {"version": row.version, "saved_at": _iso(row.updated_at)}
    except BaseException:
        db.rollback()
        raise


def _cloud_sha(db: Session, client_id) -> str:
    row = db.get(Brief, client_id)
    text = brief_mod.public_text(row.data if row else {}, brief_mod.site_domain(db, client_id))
    return brief_mod.public_full_sha(text)


def _write_brief(db, client_id, user_id, row: CompanyProfileDraft, fields, include) -> tuple:
    """Записать поля черновика в анкету под блокировкой (вызывающий уже держит черновик). Возвращает (записанные поля,
    sha до, sha после). field_changed: поле анкеты изменили в другом месте после построения черновика."""
    brief_row = brief_mod.locked(db, client_id)
    before = _cloud_sha(db, client_id)
    current = cd.base_of(brief_row.data or {})
    rendered = cd.render(row.data, row.answers or {}, include=include, fields=[f for f in cd.PROFILE_FIELDS
                                                                              if f in fields])
    patch_ = {}
    for field, value in rendered.items():
        if value == current.get(field, ""):
            continue
        if current.get(field, "") != (row.base or {}).get(field, ""):
            raise ServiceError(409, {"error": "field_changed", "field": field, "brief_value": current.get(field, ""),
                                     "draft_value": value})
        patch_[field] = value
    if patch_:
        try:
            brief_mod.apply(db, client_id, user_id, patch_, row=brief_row)
        except brief_mod.BriefError as e:
            body = {"error": e.code}
            if e.field:
                body["field"] = e.field
            if e.limit:
                body["limit"] = e.limit
            raise ServiceError(422, body) from None
    after = _cloud_sha(db, client_id)
    base = dict(row.base or {})
    for field in rendered:
        base[field] = cd.norm((brief_row.data or {}).get(field) or "")
    row.base = base
    return sorted(patch_), before, after


def _write_changes(db, client_id, user_id, row: CompanyProfileDraft, rows) -> tuple:
    """Принятые предложения (company_draft.accept): анкета меняется относительно своего подтвержденного текста, а не
    перерисовывается из черновика, поэтому неподтвержденные правки и ответы клиента в нее не уходят (раздел 2.1);
    элемент черновика получает принятое значение. field_changed как у confirm; подтвержденного значения в анкете уже
    нет: change_stale."""
    brief_row = brief_mod.locked(db, client_id)
    before = _cloud_sha(db, client_id)
    current = cd.base_of(brief_row.data or {})
    for field in sorted({c.field for c in rows}):
        if current.get(field, "") != (row.base or {}).get(field, ""):
            raise ServiceError(409, {"error": "field_changed", "field": field, "brief_value": current.get(field, ""),
                                     "draft_value": (row.base or {}).get(field, "")})
    changes = [_change_dict(c) for c in rows]
    try:
        data, texts = cd.accept(row.data, current, changes, version=row.version + 1,
                                origin=row.data.get("origin") or "")
    except cd.StaleChange as e:
        raise ServiceError(409, {"error": "change_stale", "id": str(e.args[0])}, stale=e.args[0]) from None
    row.data = data
    patch_ = {f: v for f, v in texts.items() if v != current.get(f, "")}
    if patch_:
        try:
            brief_mod.apply(db, client_id, user_id, patch_, row=brief_row)
        except brief_mod.BriefError as e:
            body = {"error": e.code}
            if e.field:
                body["field"] = e.field
            if e.limit:
                body["limit"] = e.limit
            raise ServiceError(422, body) from None
    after = _cloud_sha(db, client_id)
    base = dict(row.base or {})
    for field in texts:
        base[field] = cd.norm((brief_row.data or {}).get(field) or "")
    row.base = base
    return sorted(patch_), before, after


def _change_dict(c: CompanyProfileChange) -> dict:
    return {"id": str(c.id), "field": c.field, "action": c.action, "item_id": c.item_id, "old_text": c.old_text,
            "new_text": c.new_text, "sources": c.sources}


def _supersede_outdated(db: Session, client_id, data: dict) -> None:
    """Ждущие предложения, чья цель уже на другом основании (cd.outdated), уходят: карточка не висит и не применится к
    значению, которого клиент в ней не видел. Следующий обход посчитает предложения заново."""
    for c in db.scalars(select(CompanyProfileChange).where(CompanyProfileChange.client_id == client_id,
                                                           CompanyProfileChange.status == "pending")).all():
        if cd.outdated(data, _change_dict(c)):
            c.status = "superseded"


def _journal(db, client_id, user_id, fields, before, after, data, answers, action, extra=None) -> None:
    sources = {}
    for field in fields:
        for item in data.get("fields", {}).get(field, []):
            if cd.visible(item) and item.get("origin") == cd.SITE and item.get("sources"):
                sources.setdefault(field, []).extend(
                    {"page_path": s.get("page_path"), "quote": (s.get("quotes") or [""])[0]}
                    for s in item["sources"][:1])
    answers_hash = hashlib.sha256(json.dumps(answers or {}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    db.add(CompanyProfileConfirm(client_id=client_id, user_id=user_id, confirmed_at=now(), fields=list(fields),
                                 brief_sha_before=before, brief_sha_after=after, sources=sources,
                                 answers_hash=answers_hash))
    db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role="client", action=action,
                    detail={"fields": list(fields), "count": len(fields), **(extra or {})}))


def confirm(db: Session, client_id, user_id, version: int, seen_version: int, ops: list, seen: list) -> dict:
    """Подтверждение (раздел 8.3): одна транзакция, черновик FOR UPDATE, затем анкета FOR UPDATE. Пишет только поля из
    `seen`; в них только элементы, которые клиент видел (`added_version <= seen_version`), ввод клиента и уже
    подтвержденное; «нужно уточнить» не пишется. 409 без автоповтора: version_conflict с новыми элементами,
    field_changed с обоими значениями, service_hold."""
    try:
        _hold(db, client_id)
        try:
            row = _draft_for_write(db, client_id, user_id, version)
        except ServiceError as e:
            if e.body.get("error") == "version_conflict":
                current = db.get(CompanyProfileDraft, client_id)
                e.body["new_items"] = _new_items(current.data, seen_version) if current is not None else []
            raise
        try:
            data, answers, base = cd.apply_ops(row.data, row.answers, row.base, ops,
                                               brief_data=_brief_data(db, client_id))
        except cd.DraftError as e:
            raise _draft_error(e) from None
        row.data, row.answers, row.base = data, answers, base
        seen_set = {f for f in seen if f in cd.PROFILE_FIELDS}

        def include(item):
            return (cd.visible(item) and item.get("status") != cd.NEEDS_INPUT
                    and (item.get("status") == cd.CONFIRMED or item.get("origin") == cd.CLIENT
                         or int(item.get("added_version") or 0) <= seen_version))

        written, before, after = _write_brief(db, client_id, user_id, row, seen_set, include)
        data = dict(row.data)
        fields = {f: [dict(i) for i in items] for f, items in data.get("fields", {}).items()}
        left, new_items = set(), []
        for field in cd.PROFILE_FIELDS:
            for item in fields.get(field, []):
                if field in seen_set:  # поле записано целиком: в анкете ровно включенные элементы
                    item["ctext"] = item.get("text") if include(item) else None
                if not cd.visible(item):
                    continue
                if field in seen_set and include(item):
                    item["status"] = cd.CONFIRMED
                elif field in seen_set and item.get("status") == cd.NEEDS_INPUT:
                    left.add(field)
                elif field in seen_set:
                    new_items.append({"field": field, "id": item["id"]})
        unseen = sorted({f for f in cd.PROFILE_FIELDS if f not in seen_set and any(
            cd.visible(i) and i.get("status") != cd.CONFIRMED for i in fields.get(f, []))}
                        | {n["field"] for n in new_items})
        data["fields"], data["unseen"] = fields, unseen
        row.data = data
        at = now()
        row.version += 1
        row.updated_at, row.updated_by = at, user_id
        row.confirmed_at, row.confirmed_by = at, user_id
        row.first_opened_at = row.first_opened_at or at
        _supersede_outdated(db, client_id, data)
        _journal(db, client_id, user_id, written, before, after, data, row.answers, "company_profile.confirm",
                 {"left": len(left), "new_items": len(new_items)})
        db.commit()
        return {"confirmed_at": _iso(at), "fields": written, "left": sorted(left), "unseen": unseen,
                "new_items": new_items, "version": row.version}
    except BaseException:
        db.rollback()
        raise


def decide(db: Session, client_id, user_id, version: int, ids: list, accept: bool) -> dict:
    """Принять или отклонить предложения (раздел 6.4). Принятое сразу пишется в анкету той же транзакцией и порядком
    блокировок, что confirm; черновик получает новую version и base принятых полей."""
    try:
        _hold(db, client_id)
        row = _draft_for_write(db, client_id, user_id, version)
        try:
            wanted = [uuid.UUID(i) for i in ids]
        except ValueError:
            raise ServiceError(404, {"error": "change_not_found"}) from None
        rows = db.scalars(select(CompanyProfileChange).where(CompanyProfileChange.client_id == client_id,
                                                             CompanyProfileChange.id.in_(wanted),
                                                             CompanyProfileChange.status == "pending")
                          .with_for_update()).all() if wanted else []
        if len(rows) != len(set(wanted)):
            raise ServiceError(404, {"error": "change_not_found"})
        at = now()
        written, before, after = [], None, None
        if accept and rows:
            rows = sorted(rows, key=lambda c: (c.created_at, str(c.id)))
            written, before, after = _write_changes(db, client_id, user_id, row, rows)
        for c in rows:
            c.status, c.decided_at, c.decided_by = ("accepted" if accept else "rejected"), at, user_id
        row.version += 1
        row.updated_at, row.updated_by = at, user_id
        _supersede_outdated(db, client_id, row.data)
        if accept and rows:
            _journal(db, client_id, user_id, written, before, after, row.data, row.answers,
                     "company_profile.change_decide", {"accepted": len(rows)})
        else:
            db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role="client",
                            action="company_profile.change_decide", detail={"rejected": len(rows)}))
        db.commit()
        return {"version": row.version, "fields": written, "decided": len(rows)}
    except ServiceError as e:
        db.rollback()
        if e.stale is not None:  # устаревшая карточка уходит отдельной записью: плашка не остается навсегда
            db.execute(update(CompanyProfileChange).where(CompanyProfileChange.client_id == client_id,
                                                          CompanyProfileChange.id == uuid.UUID(str(e.stale)),
                                                          CompanyProfileChange.status == "pending")
                       .values(status="superseded"))
            db.commit()
        raise
    except BaseException:
        db.rollback()
        raise


# ---------------------------------------------------------------- прежняя анкета (PUT /api/brief)

def lock_for_brief(db: Session, client_id) -> CompanyProfileDraft | None:
    """Порядок блокировок «черновик, затем анкета» и у PUT /api/brief: строка черновика (если есть) блокируется первой,
    иначе confirm и PUT могли бы ждать друг друга крест-накрест."""
    return _lock_draft(db, client_id)


def journal_brief_put(db: Session, client_id, user_id, fields, before: str, after: str) -> None:
    """Правка полей «О компании» прежним PUT /api/brief при включенном выключателе: прямое осознанное изменение, запись
    в журнал подтверждений (раздел 8.3). base черновика не трогается: подтверждение черновика увидит field_changed."""
    fields = sorted(f for f in fields if f in cd.PROFILE_FIELDS)
    if not fields:
        return
    db.add(CompanyProfileConfirm(client_id=client_id, user_id=user_id, confirmed_at=now(), fields=fields,
                                 brief_sha_before=before, brief_sha_after=after, sources={}, answers_hash=None))
    db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role="client", action="company_profile.confirm",
                    detail={"fields": fields, "count": len(fields), "via": "brief"}))


def cloud_sha(db: Session, client_id) -> str:
    return _cloud_sha(db, client_id)
