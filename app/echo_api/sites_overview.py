"""Сводка по всем сайтам человека для экрана «Мои сайты» (Issue #1316): что подключено, что мешает, что делать дальше.

Только чтение: членства человека и, для администратора, сайты коллег на просмотр (`team_project.led`). Своих правил
здесь нет: состояния источников и публикации берутся из `client_stage` и `publish_connection`, счетчики статей из
`client_progress`, готовность брифа из `brief`, причина остановки из `service_hold`, очередь публикатора из
`client_progress.queue_state`, визиты из собранного недельного отчета. Модуль выбирает из них одно следующее действие
и группу сайта. Списки читаются пакетно, по каждому сайту отдельно читаются только заполненный бриф, статьи на
согласовании, допуск к работе, а также очередь и план месяца сайта, где больше ничего не мешает. Сотруднику для сайта
без статей считается еще весь ход подготовки (`client_progress.build`, десятки запросов), чтобы назвать остановку.

Группы (`GROUPS`): act (нужно действие того, кто ведет сайт), wait (ждем клиента или его помощника), run (дальше все
делает Echo AI), stopped (работа по сайту остановлена). Необязательное (Google, соцсети) группу не меняет: его видно
по состоянию сервиса.

Состояние сервиса (`services`): on (работает), wait (ждем: первых данных, подтверждения, нас), act (нужно действие),
off (не подключено), unknown (прочитать не удалось: это «нет данных», а не «не подключено»).

Числа только из частей отчета без данных Google, у Google одно состояние (решение 110). Тариф и последний отчет
бота участник-клиент видит не всегда, остальное одинаково для любой роли в проекте."""

import logging
from datetime import date, datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.orm import Session

from echo_api import access_invites as invites
from echo_api import (
    access_providers,
    client_overview,
    client_progress,
    client_seat,
    client_slug,
    company_profile_service,
    projects,
    release_stop,
    service_hold,
    service_package,
    site_connections,
    strategy_service,
    team_project,
    weekly_report,
    work_access,
)
from echo_api import brief as brief_mod
from echo_api import client_stage as stage_mod
from echo_api import publish_connection as pc
from echo_api.models import (
    AppUser,
    Brief,
    Connection,
    DeletionRequest,
    Site,
    SiteProbe,
    TgChannel,
    ThreadsChannelAccess,
    VkChannelAccess,
    WeeklyReportPart,
    access_invite,
    access_invite_provider,
    now,
)

log = logging.getLogger("echo_api.sites_overview")

GROUPS = ("act", "wait", "run", "stopped")
_ASK_ACCESS = ("connect_yandex", "reconnect_metrika", "reconnect_webmaster")  # доступ дает хозяин аккаунта
_SYSTEM = ("setup_running", "wait_first_data", "visits_delayed", "data_stale", "tech_error_metrika",
           "tech_error_webmaster")
_PLAN_AFTER = ("ok", "preparing", "nothing_approved", "scheduled", "queued")
# Остановки до первой статьи, которые сами не пройдут: код шага client_progress и слово для экрана. Берутся только шаги
# команды: набор тем, план и передачу делают система и исполнители, их ожидание остановкой не считается.
_STUCK = {"review_review_left": "topics", "review_waits_pages": "pages", "review_error": "error",
          "review_no_new_topics": "no_topics", "topics_dropped": "topics", "review_limit": "limit",
          "slug_random": "folder", "input_slug_random": "folder"}
RENEW_DAYS = 14  # за столько дней до конца тарифа (но не больше трети срока) пора договариваться о продлении
# клиент по ссылке еще не ответил: pending (ссылку только создали, входа не было), opened (Яндекс не тронут, но другой
# шаг клиент уже прошел), waiting (вошел в Яндекс, ждем возврата), expired (вход начал и не закончил)
_LINK_OPEN = ("pending", "opened", "waiting", "expired")
# разрешение клиент дает по новой ссылке
_BY_LINK = ("write_consent", "grant_counter_write", "grant_webmaster", "grant_counter_reading",
            "grant_counter_goals")


def _source(states: list[str]) -> str:
    """Одно состояние на аккаунт сервиса: действие важнее ожидания, ожидание важнее работающего."""
    if all(s == "off" for s in states):
        return "off"
    if any(s in ("reauth", "problem", "todo") for s in states):  # todo: подключено, но счетчик или сайт не выбран
        return "act"
    if any(s in ("waiting", "error") for s in states):
        return "wait"
    return "on"


def _google(sources: dict) -> str:
    """Одно состояние на оба источника Google, правило пары в `site_connections.google`."""
    return _source(list(site_connections.google(sources).values()))


def _links(db: Session, sites: dict) -> dict:
    """{client_id: состояние шага Яндекса} по действующей ссылке клиенту на нынешний домен сайта."""
    i, s = access_invite.c, access_invite_provider.c
    other = access_invite_provider.alias()
    # Яндекс отключили в кабинете позже, чем выпустили ссылку: она его не вернет, нужна новая (`access_routes`)
    cut = sa.exists().where(Connection.client_id == i.client_id, Connection.provider == "yandex",
                            Connection.status == "revoked", Connection.revoked_at > i.created_at)
    touched = sa.exists().where(other.c.invite_id == i.id, other.c.provider != "yandex",
                                other.c.status.in_(("waiting", "skipped", "failed", "missing")))
    rows = db.execute(sa.select(i.client_id, i.domain, s.status, s.state_expires_at, touched).outerjoin(
        access_invite_provider, sa.and_(s.invite_id == i.id, s.provider == "yandex"))
        .where(i.client_id.in_(list(sites)), i.revoked_at.is_(None), i.expires_at > now(),
               ~cut))
    out = {}
    for cid, domain, status, until, opened in rows:
        try:
            same = invites.domain_of(sites[cid].url) == domain
        except ValueError:  # адрес сайта не разобрать: ссылка к нему не относится
            same = False
        if same:
            status = "expired" if invites.login_expired(status, until) else status or "pending"
            out[cid] = "opened" if status == "pending" and opened else status
    return out


def _google_missing(db: Session, sites: dict) -> set:
    """Сайты, где клиент дал доступ к Google по последней ссылке, а сайта в его аккаунте нет: завести его самим Echo AI
    пока не может, сотруднику нужен следующий шаг. Google необязателен, группу сайта это не меняет."""
    i, s = access_invite.c, access_invite_provider.c
    last = {}
    for cid, domain, status, reason in db.execute(sa.select(i.client_id, i.domain, s.status, s.reason).join(
            access_invite_provider, sa.and_(s.invite_id == i.id, s.provider == "google"))
            .where(i.client_id.in_(list(sites))).order_by(i.created_at)):
        last[cid] = (domain, status, reason)
    return {cid for cid, (domain, status, reason) in last.items()
            if status == "missing" and reason is None and _host(sites[cid].url) == _host(domain)}


def _google_unsettled(db: Session, sites: dict) -> set:
    """Сайты, где Google подключен, а ресурс сайта выбрать не удалось или выбран не тот (`google_notes`)."""
    conns = db.scalars(sa.select(Connection).where(
        Connection.client_id.in_(list(sites)), Connection.provider == "google", Connection.status == "active")).all()
    views = dict(db.execute(sa.select(SiteProbe.client_id, SiteProbe.result).where(
        SiteProbe.client_id.in_([c.client_id for c in conns]))).all())
    return {c.client_id for c in conns
            if any(access_providers.google_notes(c, sites[c.client_id], views.get(c.client_id)).values())}


def _holds(db: Session, clients: dict) -> dict:
    requests: dict = {}
    for cid, status, created in db.execute(
            sa.select(DeletionRequest.client_id, DeletionRequest.status, DeletionRequest.created_at)
            .where(DeletionRequest.client_id.in_(list(clients)), DeletionRequest.status.in_(("new", "approved")))):
        requests.setdefault(cid, []).append((status, created))
    return {cid: service_hold.reason_for(c.status, requests.get(cid, []), site_off=c.site_off_at is not None)
            for cid, c in clients.items()}


_DRAFT_STEP = {"ready": "confirm_company", "gaps": "complete_company", "pending": "wait_company"}


def _brief(db: Session, cid, row: Brief | None, draft: dict | None) -> str | None:
    """confirm_company, если анкета пуста, а сведения собраны с сайта и ждут подтверждения; complete_company, если
    собраны не все обязательные; wait_company, пока они собираются; fill_company, если собрать нечего; fix_company при
    личных данных в тексте; approve_brief, если версия не одобрена."""
    if row is None or any(not (row.data.get(k) or "").strip() for k in brief_mod.REQUIRED):
        return _DRAFT_STEP.get(draft["state"], "fill_company") if draft is not None else "fill_company"
    state = brief_mod.public_state(db, cid, row)
    if state["findings"]:
        return "fix_company"
    return None if state["approved"] else "approve_brief"


def _renew(plan: dict | None) -> bool:
    """Тариф заканчивается или закончился. У месячного тарифа это последние 10 дней, у пробной недели два."""
    if plan is None:
        return False
    first, last = (date.fromisoformat(plan[k]) for k in ("started_on", "ends_on"))
    return plan["days_left"] <= min(RENEW_DAYS, ((last - first).days + 1) // 3)


def _access(db: Session, cid) -> str:
    """Допуск к платной работе по тому же правилу, что у сервера: ok (и сдача остатка), scheduled (оплачено, но пакет не
    начался: согласовывать рано), blocked. До включения `ECHO_PAID_ACCESS=enforce` всегда ok."""
    if not work_access.enforcing():
        return "ok"
    state = work_access.project_state(db, cid)
    return "ok" if state in ("enabled", "finishing") else "scheduled" if state == "scheduled" else "blocked"


def _package(plan: dict | None, own_limit: bool, access: str, informed: bool) -> str:
    """ok, no_package, package_ended или no_access. Причину допуска (оплата) сводка не называет никому (решение 1257),
    а участнику (не `informed`: не владелец и не сотрудник) и срок: до начала пакета и без допуска он узнает только, что
    работы стоят (решения 1079 и 1084)."""
    if access != "ok" and not informed:
        return "no_access"
    if not own_limit and plan is None:
        return "no_package"
    if not own_limit and plan["ends_on"] < service_package.today().isoformat():
        return "package_ended"
    return "no_access" if access == "blocked" else "ok"


def _host(url: str | None) -> str | None:
    """Адрес для сравнения. None: адреса нет или он не читается, сравнивать не с чем."""
    try:
        return invites.domain_of(url).removeprefix("www.") if url else None
    except ValueError:
        return None


def _visits(db: Session, sites: dict, ids: list) -> dict:
    """{client_id: визиты без роботов за последнюю собранную неделю}. Неделя старше прошлой собранной не показывается:
    это уже не «как дела сейчас», неделя прежнего адреса тоже: это числа другого сайта. Нет числа: сайта нет в
    ответе, нуль здесь только настоящий."""
    last = weekly_report.last_complete_week(service_package.today())
    w = WeeklyReportPart
    recent = (w.client_id.in_(ids), w.google.is_(False), w.week_start.between(last - timedelta(days=7), last))
    address = {(cid, week): _host((body or {}).get("site")) for cid, week, body in db.execute(
        sa.select(w.client_id, w.week_start, w.body).where(w.part == "header", *recent))}
    out = {}
    for cid, week, body in db.execute(
            sa.select(w.client_id, w.week_start, w.body)
            .where(w.part == "summary_yandex", *recent)
            .order_by(w.week_start)):  # не больше двух недель на сайт: свежая ложится поверх прошлой
        out.pop(cid, None)
        old, site = address.get((cid, week)), _host(sites[cid].url) if cid in sites else None
        if old and site and old != site:
            continue
        for source in (body or {}).get("sources") or []:
            item = ((source.get("changes") or {}).get("visits_no_robots") or {}) if source.get("key") == "goals" else {}
            if item.get("now") is not None:
                out[cid] = {"week_start": week.isoformat(), "count": item["now"], "before": item.get("before"),
                            "pct": item.get("pct")}
    return out


def _queue(db: Session, client, publish: str | None, publisher: str, ours: str) -> tuple[str, dict] | None:
    """Согласованная статья, которая сама не выйдет, это не «все работает»: причина та же, что в карточке клиента.
    None: готовых к выходу статей нет. Статья, которой нужен человек, важнее идущих рядом сама. Остановку сразу у всех
    сайтов снимает команда на сервере, поэтому «Нужно действие» она не ставит ни одному."""
    state, when = client_progress.queue_state(db, client, now())
    if not state:
        return None
    hand = client_progress.hand_queue(db, client, now())

    def stopped(group, reason):
        return group, {"code": "queue_stopped", "who": "team", "reason": reason}

    by_hand = publish == "manual"  # статьи ставит человек: таймер публикатора на них не влияет
    if hand == "manual" or (by_hand and state in ("go", "auto_blocked", "limit_zero", "index_share_hold")):
        return "act", {"code": "manual_ready", "who": "me"}
    if client_progress.unqueued(db, client):
        return stopped(ours, "no_publication")
    # Ручная, но сервер ее пока не выдаст: важна причина. Если рядом сейчас выйдет статья публикатора, срез снимет он.
    if state == "manual" or (hand and not (state == "go" and publisher == "on")):
        state = hand
    if state in ("date", "starts") and (by_hand or publisher == "on"):
        day = when.astimezone(service_package.MSK).date() if isinstance(when, datetime) else when
        return "run", {"code": "scheduled" if state == "date" else "starts", "who": "none", "date": day.isoformat()}
    if publisher == "hold" or state == "restore_hold":
        return stopped("run", "restore_hold")
    if state == "index_share_hold":  # снимется само: действия ни от кого не нужно
        return stopped("run", state)
    if state in client_progress.QUEUE_STOP:
        return stopped(ours, state)
    if publisher != "on":
        return stopped("run", "publisher_off")
    return "run", {"code": "queued", "who": "system"}


def _next(facts: dict, staff: bool) -> tuple[str, dict]:
    """(группа, следующее действие). Порядок: остановка, адрес сайта, сбой публикации, доступы и данные, пауза,
    публикация на сайте, компания, согласование, пакет, статьи. Сбой публикации и пакет решает сотрудник: у него это
    «Нужно действие», у клиента ожидание нас."""
    ours = "act" if staff else "run"

    def step(group, code, who, **extra):
        return group, {"code": code, "who": who, **{k: v for k, v in extra.items() if v is not None}}

    if facts["hold"]:
        return step("stopped", facts["hold"], "me" if facts["hold"] == service_hold.SITE_OFF else "team")
    if not facts["has_site"]:
        return step("act", "add_site", "me")
    pubs, articles = facts["counts"]["pubs"], facts["counts"]["articles"]
    if pubs["failed"] or pubs["unknown"] or facts["counts"]["needs_human"]:
        return step(ours, "publish_problem", "team")
    analytics = facts["analytics"]
    code = analytics["code"]
    if code in _ASK_ACCESS:
        link = facts["link"]
        if link in _LINK_OPEN:
            return step("wait", "wait_access", "client", reason=link)
        # клиент ответил по ссылке отказом или не тем аккаунтом: причину называет карточка ссылки
        return step("act", "ask_access" if code == "connect_yandex" else "ask_access_again", "me", reason=link)
    if code in ("fix_metrika", "fix_webmaster", "pick_counter", "pick_host"):
        return step("act", code, "me", reason=analytics.get("reason"))
    if code == "site_setup" and facts["link"] in _LINK_OPEN and analytics["reason"] in _BY_LINK \
            and analytics.get("by_link"):
        return step("wait", "wait_access", "client", reason=facts["link"])
    if code == "site_setup" and analytics["urgent"]:
        return step("act", code, "me", reason=analytics["reason"])
    if facts["paused"]:
        return step("stopped", "paused", facts["paused"])
    publish = facts["publish"]
    if publish in ("action_required", "error"):
        return step("act", "publish_" + publish, "me", reason="dns_pending" if facts.get("dns") else None)
    if facts.get("format"):  # формат статей ждет не команду (Issue #1802): то же дело, что в карточке
        return step("act", "publish_action_required", "me", reason="format_" + facts["format"])
    if facts["brief"] == "wait_company":  # сервер изучает сайт: заполнять анкету руками рано
        return step("run", "wait_company", "system")
    if facts["brief"]:
        return step("act", facts["brief"], "me")
    review = articles["in_review"] and facts["access"] == "ok"
    if review and facts["reviewer"] != "seat":  # раньше пакета: остаток закончившегося выходит без доплаты
        return step("act", "review_articles", facts["reviewer"], count=articles["in_review"])
    if facts["package"] != "ok":
        return step(ours, facts["package"], "team")
    if publish == "developer_pending":
        return step("wait", "wait_helper", "client")
    if code == "site_setup":  # счетчик и сайт выбраны, но на самом сайте чего-то не хватает
        return step("act", code, "me", reason=analytics["reason"])
    if code == "check_counter":
        return step("act", "check_counter", "me")
    if review:  # согласует вошедший клиент (client_seat): это ожидание, дела сотрудника раньше него
        return step("wait", "review_articles", "seat", count=articles["in_review"])
    if facts["merge"]:  # статья отправлена, ее слияние или сборка на стороне сайта клиента
        return step("wait", "wait_merge", "client")
    if facts["counts"]["index_wait"]:  # PR открыт, но держим его мы: запрет новых статей (решение 1344)
        return step("run", "queue_stopped", "team", reason="index_share_hold")
    if publish is None:
        return step("act", "publish_unknown", "me")
    if publish == "team_pending":
        return step("run", "publish_team_pending", "team")
    if facts["access"] == "scheduled":  # до начала пакета статьи не пишутся, а согласование сервер не примет
        return step("run", "starts", "none", date=facts["starts"])
    if code in _SYSTEM:
        return step("run", code, "system", reason=analytics.get("reason") if code == "wait_first_data" else None)
    if articles["revision_requested"] and not articles["approved"] + articles["automatic"]:
        return step("run", "revision_requested", "team")
    if not sum(articles.values()):
        return step("run", "preparing", "system")
    if sum(articles.values()) == articles["rejected"]:
        return step("run", "nothing_approved", "team")
    return step("run", "ok", "none")


def _stuck(db: Session, client, info: dict, count: dict, owner: bool) -> tuple[str, dict] | None:
    """Статей еще нет, а подготовка ждет сотрудника: без этого сайт выглядел бы как «готовим первые статьи».
    Согласованный план уже пишут, поэтому шаг стратегии (темы сверх плана, набор для следующего) его не держит."""
    try:
        with db.begin_nested():
            steps = client_progress.build(db, client, info=info, counts=count,
                                          publish={"state": info["publish"]} if info["publish"] else None)["steps"]
            planned = any(s["key"] == "plan" and s["done"] for s in steps)
            codes = [s["code"] for s in steps if s["state"] == "blocked" and s["who"] == "team"
                     and not (planned and s["key"] == "strategy")]
            # без имени папки авторы не получат бриф, и набора тем не будет никогда
            if client_slug.needs_manual(db, client):
                codes.append("slug_random")
    except Exception as exc:  # noqa: BLE001 - одна карточка не роняет список сайтов, в журнале только тип ошибки
        log.warning("ход подготовки сайта не прочитан (%s)", type(exc).__name__)
        return None
    reason = next((_STUCK[c] for c in codes if c in _STUCK), None)
    if reason is None:
        return None
    who = "team" if reason != "pages" else "me" if owner else "client"  # проверку сайта запускает владелец проекта
    return "act", {"code": "prepare_stuck", "who": who, "reason": reason}


def _gaps(facts: dict, code: str) -> list[dict]:
    """Дела сотрудника, которые не видны за следующим действием (`code`): сведения о компании и статьи на согласовании.
    Тарифа и подключений здесь нет: у них в строке свои столбцы. У остановленного сайта и сайта без адреса дел нет."""
    if facts["hold"] or not facts["has_site"]:
        return []
    count = facts["counts"]["articles"]["in_review"]
    out = [{"code": facts["brief"], "who": "me"}] if facts["brief"] not in (None, "wait_company") else []
    if count and facts["access"] == "ok" and facts["reviewer"] != "seat":  # после входа клиента статьи согласует он
        out.append({"code": "review_articles", "who": facts["reviewer"], "count": count})
    return [g for g in out if g["code"] != code]


def _paused(client, user_id) -> str | None:
    """Кто снимает паузу: сам человек, другой владелец проекта или команда (правило `content.resume_client`)."""
    if client.publishing_paused_at is None:
        return None
    if client.publishing_paused_role != "client":
        return "team"
    return "me" if client.publishing_paused_by == user_id else "client"


def build(db: Session, user: AppUser) -> list[dict]:
    """Строки в порядке списка проектов: сайты человека, затем сайты коллег, открытые ему на просмотр (решение 1442).
    Общий сайт команды по назначению (решение 1240) без членства сюда не входит."""
    out = _rows(db, user, projects.memberships(db, user))
    if team_project.sees_clients(db, user):
        try:
            with db.begin_nested():
                out += _rows(db, user, [(client, role) for client, _, _, role, _ in team_project.led(db, user)])
        except Exception as exc:  # noqa: BLE001 - чужой сайт не роняет сводку по своим, в журнале только тип ошибки
            log.warning("сводка сайтов коллег не прочитана (%s)", type(exc).__name__)
    return out


def one(db: Session, user: AppUser, member: tuple) -> list[dict]:
    """Строка одного сайта из того же расчета: «Обзор» и «Подключения» сотрудника называют то же следующее действие,
    что «Мои сайты» (№1206). member: пара (клиент, роль)."""
    return _rows(db, user, [member])


def for_clients(db: Session, user: AppUser, members: list) -> list[dict]:
    """Те же строки для списка «Клиенты» сотрудника (`clients_routes`). members: пары (клиент, роль в нем)."""
    return _rows(db, user, members)


def _rows(db: Session, user: AppUser, members: list) -> list[dict]:
    clients, owned = {c.id: c for c, _ in members}, {c.id for c, role in members if role == "owner"}
    ids = list(clients)
    if not ids:
        return []
    staff = user.platform_role != "client"
    dns: set = set()  # блог заведен, осталась запись домена: «некуда публиковать» про такой сайт неправда
    formats: dict = {}  # формат статей ждет клиента, а не команду
    infos = stage_mod.stages(db, ids, lambda session, some: pc.states(session, some, dns, formats))
    counts = client_progress.article_counts(db, ids)
    sites = {s.client_id: s for s in db.scalars(sa.select(Site).where(Site.client_id.in_(ids)))}
    packages, visits = client_overview.plans(db, ids), _visits(db, sites, ids)
    reports = site_connections.reports(db, ids)
    briefs = {b.client_id: b for b in db.scalars(sa.select(Brief).where(Brief.client_id.in_(ids)))}
    drafts = company_profile_service.draft_states(db, list(sites.values()))
    publisher = pc.publisher_state(db)
    channels = {m: dict(db.execute(sa.select(m.client_id, m.status).where(m.client_id.in_(ids))).all())
                for m in (TgChannel, VkChannelAccess, ThreadsChannelAccess)}
    # Ссылка просит доступ у клиента. Сам клиент подключает сервис кнопкой, ждать ему некого.
    links, holds = _links(db, sites) if staff else {}, _holds(db, clients)
    no_google = _google_missing(db, sites) if staff else set()
    unsettled = _google_unsettled(db, sites) if staff else set()
    seats = client_seat.people(db, ids)
    out = []
    for cid in ids:
        client, info, count = clients[cid], infos[cid], counts[cid]
        sources, publish, plan = info["sources"], info["publish"], packages.get(cid)
        own_limit = client.strategy_month_override is not None  # объем задан вручную: статьи пишутся и без пакета
        access, informed = _access(db, cid), staff or cid in owned
        analytics = stage_mod.next_action(info["stage"], sources, info["setup"])
        facts = {
            "hold": holds[cid], "has_site": cid in sites, "counts": count, "link": links.get(cid),
            "analytics": analytics, "publish": publish, "dns": cid in dns,
            "format": formats.get(cid),
            "paused": _paused(client, user.id),
            "merge": count["pubs"]["awaiting"] > count["page_wait"] + count["index_wait"],
            "brief": _brief(db, cid, briefs.get(cid), drafts.get(cid)),
            "package": _package(plan, own_limit, access, informed), "access": access,
            "starts": plan and plan["started_on"],
            # статьи согласует этот человек (me), вошедший клиент сотрудника (seat) или владелец своего кабинета
            "reviewer": "me" if user.id in seats.get(cid, ()) else "seat" if cid in seats
            else "me" if cid in owned else "client",
        }
        group, step = _next(facts, staff)
        # недостающий код на сайте подождет: аналитика уже есть, а готовая статья стоит
        later = step["code"] == "site_setup" and not analytics.get("urgent")
        asked = step["code"] == "review_articles" and step["who"] == "seat"  # ждем клиента, но свои дела важнее
        if step["code"] == "ok" or step["code"] in _SYSTEM or later or asked:
            queue = _queue(db, client, publish, publisher, "act" if staff else "run")
            # ожидание данных важнее обещания «выйдет такого-то числа», но не важнее остановленной публикации
            if queue and (step["code"] == "ok" or queue[1]["code"] in ("manual_ready", "queue_stopped")):
                group, step = queue
        # план месяца согласует система; если владелец взял это на себя, без него следующие статьи не напишут
        before = _PLAN_AFTER + (("site_setup",) if later else ()) + (("review_articles",) if asked else ())
        if step["code"] in before and strategy_service.awaits_approval(db, cid):
            group, step = "act", {"code": "approve_plan", "who": "me"}
        if user.id in seats.get(cid, ()):  # сайт ведет сотрудник: у вошедшего клиента одно дело, согласовать статьи
            if count["articles"]["in_review"] and access == "ok" and not facts["hold"]:
                group, step = "act", {"code": "review_articles", "who": "me", "count": count["articles"]["in_review"]}
            elif step["who"] == "me":  # остановку не прячем, но снимает ее сотрудник
                group, step = (group, {**step, "who": "team"}) if group == "stopped" else (
                    "run", {"code": "managed", "who": "team"})
        google = _google(sources)
        if step["code"] == "ok" and google == "off" and cid in no_google:
            step = {**step, "reason": "google_missing"}
        elif step["code"] == "ok" and cid in unsettled:
            step = {**step, "reason": "google_choice"}
        if step["code"] == "queue_stopped" and step.get("reason") == "index_share_hold" \
                and release_stop.reason(db, client, now()) == "index":  # причина и день проверки, как в «Статьях»
            step = {**step, "index": release_stop.index_detail(db, client, now())}
        if staff and step["code"] == "preparing":
            group, step = _stuck(db, client, info, count, cid in owned) or (group, step)
        renew = not own_limit and _renew(plan)
        if staff and renew and group in ("wait", "run"):
            group, step = "act", {"code": "renew_package", "who": "team"}
        out.append({
            "id": str(cid), "group": group, "next": step,
            "services": {
                "yandex": _source([sources["metrika"]["state"], sources["webmaster"]["state"]]),
                "google": google,
                "site": "off" if cid not in sites else site_connections.PUBLISH.get(publish, "unknown"),
                "telegram": site_connections.CHANNEL.get(channels[TgChannel].get(cid, ""), "off"),
                "vk": site_connections.CHANNEL.get(channels[VkChannelAccess].get(cid, ""), "off"),
                "threads": site_connections.CHANNEL.get(channels[ThreadsChannelAccess].get(cid, ""), "off"),
            },
            "articles": {"published": count["pubs"]["published"], "in_review": count["articles"]["in_review"]},
            "package": {k: plan[k] for k in ("title", "kind", "started_on", "ends_on", "days_left")} | {
                "renew": renew, "awaits_first_article": plan.get("awaits_first_article", False),
            } if plan and (informed or access == "ok") else None,
            "visits": visits.get(cid),
            "report": reports[cid] if informed else None,
            **({"gaps": _gaps(facts, step["code"])} if staff else {}),
        })
    return out


