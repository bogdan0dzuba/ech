"""Роботы нейросетей: запись агрегатов, состояние службы, срок хранения и вид для кабинета (Issue #611, docs/AI-BOTS.md).

В базе только агрегаты без адресов и строк агента (ai_bot_visit) и одна строка состояния службы (ai_bot_collector).
Срок хранения агрегатов 400 дней (решение 147 предв.): очищает прогон echo-audit-retention.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

from sqlalchemy import delete, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from echo_api import ai_bots
from echo_api.models import AiBotCollector, AiBotVisit, ClientBlog, now

RETENTION_DAYS = 400
FRESH_FOR = timedelta(minutes=30)  # служба пишет раз в 5 минут; дольше 30 минут без записи = служба не работает
NOTE = ("Визит робота не цитирование и не рекомендация: робот прочитал страницу, но это не значит, что нейросеть "
        "покажет или посоветует вас. Считаются только статьи блога на нашем поддомене.")


def host_map(db: Session) -> dict:
    """Имя блога -> client_id только у подтвержденных и включенных блогов (их и раздает Caddy)."""
    rows = db.execute(select(ClientBlog.host, ClientBlog.client_id)
                      .where(ClientBlog.verified_at.is_not(None), ClientBlog.enabled.is_(True))).all()
    return {h: c for h, c in rows}


def known_paths(db: Session, pairs: set) -> dict:
    """(client_id, day) -> пути, уже записанные за этот день (для предела путей на клиента и день)."""
    out: dict = {}
    for cid, day in pairs:
        out[(cid, day)] = set(db.scalars(select(AiBotVisit.path).distinct()
                                         .where(AiBotVisit.client_id == cid, AiBotVisit.day == day)))
    return out


def save(db: Session, rows: dict, at: datetime) -> int:
    """rows: (client_id, day, family, class, path, status) -> число; прибавляет к уже записанному. Возвращает число строк."""
    for (cid, day, family, cls, path, status), n in sorted(rows.items(), key=lambda kv: tuple(map(str, kv[0]))):
        stmt = insert(AiBotVisit).values(client_id=cid, day=day, family=family, bot_class=cls, path=path,
                                         verification=status, hits=n, updated_at=at)
        db.execute(stmt.on_conflict_do_update(
            index_elements=["client_id", "day", "family", "bot_class", "path", "verification"],
            set_={"hits": AiBotVisit.hits + stmt.excluded.hits, "updated_at": at}))
    return len(rows)


def save_state(db: Session, *, started_at: datetime, at: datetime, ranges: dict, received: int, dropped: int,
               unknown_host: int) -> None:
    stmt = insert(AiBotCollector).values(id=1, started_at=started_at, flushed_at=at, ranges=ranges, received=received,
                                         dropped=dropped, unknown_host=unknown_host)
    db.execute(stmt.on_conflict_do_update(index_elements=["id"], set_={
        "started_at": started_at, "flushed_at": at, "ranges": ranges, "received": received, "dropped": dropped,
        "unknown_host": unknown_host}))


def purge_expired(db: Session, today: date | None = None) -> int:
    today = today or now().astimezone(ai_bots.MSK).date()
    res = db.execute(delete(AiBotVisit).where(AiBotVisit.day < today - timedelta(days=RETENTION_DAYS)))
    return res.rowcount or 0


def client_view(db: Session, client_id, days: int = 30, at: datetime | None = None) -> dict:
    """Что видит клиент. «Нет данных» отдельными состояниями, а не нулем: блога на нашем поддомене нет, блог еще не
    работает, служба подсчета не запускалась. Подделки в общие числа не входят и показываются отдельно."""
    at = at or now()
    today = at.astimezone(ai_bots.MSK).date()
    since = today - timedelta(days=days - 1)
    base = {"note": NOTE, "days": days, "since": since.isoformat(), "until": today.isoformat(),
            "statuses": ai_bots.STATUS_LABELS}
    blog = db.scalar(select(ClientBlog).where(ClientBlog.client_id == client_id))
    if blog is None:
        return base | {"state": "no_blog"}
    if blog.verified_at is None or not blog.enabled:
        return base | {"state": "blog_not_live", "host": blog.host}
    col = db.get(AiBotCollector, 1)
    if col is None:
        return base | {"state": "no_collector", "host": blog.host}
    collector = {"flushed_at": col.flushed_at.isoformat(), "fresh": at - col.flushed_at <= FRESH_FOR}
    rows = db.execute(
        select(AiBotVisit.family, AiBotVisit.bot_class, AiBotVisit.verification, func.sum(AiBotVisit.hits))
        .where(AiBotVisit.client_id == client_id, AiBotVisit.day >= since, AiBotVisit.day <= today)
        .group_by(AiBotVisit.family, AiBotVisit.bot_class, AiBotVisit.verification)).all()
    classes = {c: {"class": c, "label": ai_bots.CLASS_LABELS[c], "hits": 0, "confirmed": 0} for c in ai_bots.CLASSES}
    families: dict = {}
    fake = 0
    for family, cls, status, n in rows:
        n = int(n)
        bot = ai_bots.FAMILIES.get(family)
        fam = families.setdefault(family, {"family": family, "publisher": bot.publisher if bot else "",
                                           "class": cls, "hits": 0,
                                           "by_status": {s: 0 for s in ai_bots.STATUSES}})
        fam["by_status"][status] += n
        if status == ai_bots.FAKE:
            fake += n
            continue
        fam["hits"] += n
        if cls in classes:
            classes[cls]["hits"] += n
            if status == ai_bots.CONFIRMED:
                classes[cls]["confirmed"] += n
    paths = db.execute(
        select(AiBotVisit.path, func.sum(AiBotVisit.hits).label("n"))
        .where(AiBotVisit.client_id == client_id, AiBotVisit.day >= since, AiBotVisit.day <= today,
               AiBotVisit.verification != ai_bots.FAKE, AiBotVisit.bot_class != "search")
        .group_by(AiBotVisit.path).order_by(text("n DESC"), AiBotVisit.path).limit(20)).all()
    return base | {
        "state": "ok", "host": blog.host, "collector": collector,
        "classes": list(classes.values()),
        "families": sorted(families.values(), key=lambda f: (-f["hits"], f["family"])),
        "fake_hits": fake,
        "top_paths": [{"path": p, "hits": int(n)} for p, n in paths],
    }
