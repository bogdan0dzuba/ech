"""Сводка по всем сайтам человека для экрана «Мои сайты» (Issue #1316): что подключено, что мешает, что делать дальше.

Только чтение и только членства человека. Своих правил здесь нет: состояния источников и публикации берутся из
`client_stage` и `publish_connection`, счетчики статей из `client_progress`, готовность брифа из `brief`, причина
остановки из `service_hold`, очередь публикатора из `client_progress.queue_state`. Модуль выбирает из них одно
следующее действие и группу сайта. Списки читаются пакетно: число запросов не растет с числом сайтов, кроме брифа с
нехваткой данных, статей на согласовании и очереди сайта, где больше ничего не мешает.

Группы (`GROUPS`): act (нужно действие того, кто ведет сайт), wait (ждем клиента или его помощника), run (дальше все
делает Echo AI), stopped (работа по сайту остановлена). Необязательное (Google, соцсети) группу не меняет: его видно
по состоянию сервиса.

Состояние сервиса (`services`): on (работает), wait (ждем: первых данных, подтверждения, нас), act (нужно действие),
off (не подключено), unknown (прочитать не удалось: это «нет данных», а не «не подключено»).

Чисел здесь нет, у Google только состояние (решение 110): ответ одинаков для любой роли в проекте."""

from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Session

from echo_api import access_invites as invites
from echo_api import brief as brief_mod
from echo_api import client_overview, client_progress, projects, service_hold, service_package
from echo_api import client_stage as stage_mod
from echo_api import publish_connection as pc
from echo_api.models import (
    AppUser,
    Brief,
    DeletionRequest,
    Site,
    TgChannel,
    VkChannelAccess,
    access_invite,
    access_invite_provider,
    now,
)

GROUPS = ("act", "wait", "run", "stopped")
_ASK_ACCESS = ("connect_yandex", "reconnect_metrika", "reconnect_webmaster")  # доступ дает хозяин аккаунта
_SYSTEM = ("wait_first_data", "visits_delayed", "data_stale", "tech_error_metrika", "tech_error_webmaster")
_ENDED = {"ends_on": ""}  # пакета нет: как закончившийся
_LINK_OPEN = ("pending", "waiting")  # клиент по ссылке еще не ответил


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
    """Search Console и GA4 необязательны порознь: невыбранный GA4 при работающем Search Console не действие."""
    states = [s for s in (sources["gsc"]["state"], sources["ga4"]["state"]) if s not in ("off", "todo")]
    if states:
        return _source(states)
    return "act" if "todo" in (sources["gsc"]["state"], sources["ga4"]["state"]) else "off"


_PUBLISH = {"connected": "on", "manual": "on", "action_required": "off", "developer_pending": "wait",
            "team_pending": "wait", "error": "act"}
_CHANNEL = {"active": "on", "needs_action": "act"}


def _links(db: Session, sites: dict) -> dict:
    """{client_id: состояние шага Яндекса} по действующей ссылке клиенту на нынешний домен сайта."""
    i, s = access_invite.c, access_invite_provider.c
    rows = db.execute(sa.select(i.client_id, i.domain, s.status).outerjoin(
        access_invite_provider, sa.and_(s.invite_id == i.id, s.provider == "yandex"))
        .where(i.client_id.in_(list(sites)), i.revoked_at.is_(None), i.expires_at > now()))
    out = {}
    for cid, domain, status in rows:
        try:
            same = invites.domain_of(sites[cid].url) == domain
        except ValueError:  # адрес сайта не разобрать: ссылка к нему не относится
            same = False
        if same:
            out[cid] = status or "pending"
    return out


def _holds(db: Session, clients: dict) -> dict:
    requests: dict = {}
    for cid, status, created in db.execute(
            sa.select(DeletionRequest.client_id, DeletionRequest.status, DeletionRequest.created_at)
            .where(DeletionRequest.client_id.in_(list(clients)), DeletionRequest.status.in_(("new", "approved")))):
        requests.setdefault(cid, []).append((status, created))
    return {cid: service_hold.reason_for(c.status, requests.get(cid, []), site_off=c.site_off_at is not None)
            for cid, c in clients.items()}


def _brief(db: Session, cid, row: Brief | None) -> str | None:
    """fill_company, если обязательные поля пусты или в тексте личные данные; approve_brief, если версия не одобрена."""
    if row is None or any(not (row.data.get(k) or "").strip() for k in brief_mod.REQUIRED):
        return "fill_company"
    state = brief_mod.public_state(db, cid, row)
    if state["findings"]:
        return "fix_company"
    return None if state["approved"] else "approve_brief"


def _queue(db: Session, client, publish: str | None, publisher: str, ours: str) -> tuple[str, dict] | None:
    """Согласованная статья, которая сама не выйдет, это не «все работает»: причина та же, что в карточке клиента.
    None: готовых к выходу статей нет. Остановку сразу у всех сайтов снимает команда на сервере, поэтому «Нужно
    действие» она не ставит ни одному."""
    state, when = client_progress.queue_state(db, client, now())
    if not state:
        return None

    def stopped(group, reason):
        return group, {"code": "queue_stopped", "who": "team", "reason": reason}

    by_hand = publish == "manual"  # статьи ставит человек: таймер публикатора на них не влияет
    if state in ("date", "starts") and (by_hand or publisher == "on"):
        day = when.astimezone(service_package.MSK).date() if isinstance(when, datetime) else when
        return "run", {"code": "scheduled" if state == "date" else "starts", "who": "none", "date": day.isoformat()}
    if state == "manual" or (by_hand and state != "no_publication"):
        return "act", {"code": "manual_ready", "who": "me"}
    if publisher == "hold" or state == "restore_hold":
        return stopped("run", "restore_hold")
    if state in client_progress.QUEUE_STOP:
        return stopped(ours, state)
    if publisher != "on":
        return stopped("run", "publisher_off")
    return "run", {"code": "queued", "who": "system"}


def _next(facts: dict, staff: bool) -> tuple[str, dict]:
    """(группа, следующее действие). Порядок: остановка, адрес сайта, сбой публикации, доступы и данные, пауза,
    публикация на сайте, компания, пакет, статьи. Сбой публикации и пакет решает сотрудник: у него это «Нужно
    действие», у клиента ожидание нас."""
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
            return step("wait", "wait_access", "client")
        # клиент ответил по ссылке отказом или не тем аккаунтом: причину называет карточка ссылки
        return step("act", "ask_access" if code == "connect_yandex" else "ask_access_again", "me", reason=link)
    if code in ("fix_metrika", "fix_webmaster", "pick_counter", "pick_host"):
        return step("act", code, "me", reason=analytics.get("reason"))
    if facts["paused"]:
        return step("stopped", "paused", facts["paused"])
    publish = facts["publish"]
    if publish in ("action_required", "error"):
        return step("act", "publish_" + publish, "me")
    if facts["brief"]:
        return step("act", facts["brief"], "me")
    if facts["no_package"]:
        return step(ours, "no_package", "team")
    if articles["in_review"]:
        return step("act", "review_articles", "me", count=articles["in_review"])
    if publish == "developer_pending":
        return step("wait", "wait_helper", "client")
    if code == "check_counter":
        return step("act", "check_counter", "me")
    if facts["merge"]:  # статья отправлена, ее слияние или сборка на стороне сайта клиента
        return step("wait", "wait_merge", "client")
    if publish is None:
        return step("act", "publish_unknown", "me")
    if publish == "team_pending":
        return step("run", "publish_team_pending", "team")
    if code in _SYSTEM:
        return step("run", code, "system")
    if articles["revision_requested"] and not articles["approved"] + articles["automatic"]:
        return step("run", "revision_requested", "team")
    if not sum(articles.values()):
        return step("run", "preparing", "system")
    if sum(articles.values()) == articles["rejected"]:
        return step("run", "nothing_approved", "team")
    return step("run", "ok", "none")


def _paused(client, user_id) -> str | None:
    """Кто снимает паузу: сам человек, другой владелец проекта или команда (правило `content.resume_client`)."""
    if client.publishing_paused_at is None:
        return None
    if client.publishing_paused_role != "client":
        return "team"
    return "me" if client.publishing_paused_by == user_id else "client"


def build(db: Session, user: AppUser) -> list[dict]:
    """Строки в порядке списка проектов. Общий сайт команды, где человек не состоит, сюда не входит."""
    clients = {c.id: c for c, _role in projects.memberships(db, user)}
    ids = list(clients)
    if not ids:
        return []
    staff, today = user.platform_role != "client", service_package.today().isoformat()
    infos = stage_mod.stages(db, ids, pc.states)
    counts = client_progress.article_counts(db, ids)
    packages = client_overview.plans(db, ids)
    sites = {s.client_id: s for s in db.scalars(sa.select(Site).where(Site.client_id.in_(ids)))}
    briefs = {b.client_id: b for b in db.scalars(sa.select(Brief).where(Brief.client_id.in_(ids)))}
    publisher = pc.publisher_state(db)
    channels = {m: dict(db.execute(sa.select(m.client_id, m.status).where(m.client_id.in_(ids))).all())
                for m in (TgChannel, VkChannelAccess)}
    # Ссылка просит доступ у клиента. Сам клиент подключает сервис кнопкой, ждать ему некого.
    links, holds = _links(db, sites) if staff else {}, _holds(db, clients)
    out = []
    for cid in ids:
        client, info, count = clients[cid], infos[cid], counts[cid]
        sources, publish = info["sources"], info["publish"]
        group, step = _next({
            "hold": holds[cid], "has_site": cid in sites, "counts": count, "link": links.get(cid),
            "analytics": stage_mod.next_action(info["stage"], sources), "publish": publish,
            "paused": _paused(client, user.id), "merge": count["pubs"]["awaiting"] > count["page_wait"],
            "brief": _brief(db, cid, briefs.get(cid)),
            "no_package": client.strategy_month_override is None and packages.get(cid, _ENDED)["ends_on"] < today,
        }, staff)
        if step["code"] == "ok" or step["code"] in _SYSTEM:
            queue = _queue(db, client, publish, publisher, "act" if staff else "run")
            # ожидание данных важнее обещания «выйдет такого-то числа», но не важнее остановленной публикации
            if queue and (step["code"] == "ok" or queue[1]["code"] in ("manual_ready", "queue_stopped")):
                group, step = queue
        out.append({
            "id": str(cid), "group": group, "next": step,
            "services": {
                "yandex": _source([sources["metrika"]["state"], sources["webmaster"]["state"]]),
                "google": _google(sources),
                "site": "off" if cid not in sites else _PUBLISH.get(publish, "unknown"),
                "telegram": _CHANNEL.get(channels[TgChannel].get(cid), "off"),
                "vk": _CHANNEL.get(channels[VkChannelAccess].get(cid), "off"),
            },
            "articles": {"published": count["pubs"]["published"], "in_review": count["articles"]["in_review"]},
        })
    return out


