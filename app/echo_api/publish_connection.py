"""Единый честный статус «подключена ли автоматическая публикация статей на сайт клиента» (экран «Статьи», кабинет).

Основа одна: `publishing.live.site_target` (то же правило, что у публикатора, без обращения к сайту и без ключей).
Здесь оно сводится к пяти клиентским состояниям плюс одному служебному:

- connected: автоматическая публикация доступна (канал рабочий);
- action_required: нужно действие клиента (`fix` говорит какое);
- developer_pending: клиент передал подключение агенту или разработчику, ждем их;
- team_pending: доступ есть, остальное делает Echo AI, клиенту делать нечего;
- manual: статьи клиент ставит в раздел сайта сам (ручная публикация);
- error: доступ перестал работать или спорит с ответом клиента; `fix` называет способ исправления.

Служебное: action_required с fix `no_site`, когда у клиента нет сайта.

Правило честности: сохраненный адрес блога подключением не считается (раздел сайта без доступа = manual), подключено
только то, что `site_target` признал рабочим. Кнопка «Проверить подключение» (`check`) перечитывает сохраненный доступ
живой проверкой и отдает свежий статус, не дожидаясь первой статьи.

Пароли, токены и ответы чужих сервисов сюда не попадают: в ответе только коды причин.
"""
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import blog as blog_mod
from echo_api import repo_access, service_hold, wp_credentials
from echo_api.models import AuditLog, Site, now
from echo_api.publishing.live import site_target

HANDOFFS = ("agent", "developer", "later")
STATES = ("connected", "action_required", "developer_pending", "team_pending", "manual", "error")


class PublishConnectionError(Exception):
    """Запрос не выполнен: code для кабинета, status для ответа API."""

    def __init__(self, code: str, status: int = 422):
        super().__init__(code)
        self.code, self.status = code, status


def _iso(value):
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=now().tzinfo)).isoformat()


def _site(db: Session, client_id) -> Site | None:
    return db.scalar(select(Site).where(Site.client_id == client_id))


def _attention_fix(db: Session, client_id, kind: str) -> str:
    """Что не так с доступом, который перестал работать: код причины из последней проверки или общий код."""
    if kind == "repo":
        row = repo_access.get(db, client_id)
        return (row.reason if row is not None and row.reason else None) or "repo_needs_action"
    if kind == "wordpress":
        row = wp_credentials.get(db, client_id)
        return (row.reason if row is not None and row.reason else None) or "wp_needs_attention"
    return kind + "_needs_attention"


def _dns_pending(db: Session, client_id, kind: str) -> bool:
    """Блог на поддомене включен, а владение именем не подтверждено: клиенту остается запись в DNS."""
    if kind != "blog":
        return False
    blog = blog_mod.get(db, client_id)
    return blog is not None and blog.enabled and blog.verified_at is None


def status(db: Session, client_id) -> dict:
    """Единый статус подключения (формат: docs в модуле). Без обращения к сайту клиента."""
    site = _site(db, client_id)
    if site is None:
        return {"state": "action_required", "kind": None, "reason": "no_site", "fix": "no_site", "handoff": None,
                "handoff_at": None, "blog_place": None, "blog_url": None}
    target = site_target(db, client_id)
    kind, reason = target["kind"], target["reason"]
    fix = None
    if target["ready"]:
        state = "connected"
    elif reason in ("format_pending", "server_pending"):
        state = "team_pending"
    elif reason == "needs_attention":
        state, fix = "error", _attention_fix(db, client_id, kind)
    elif reason in ("place_conflict", "engine_unknown", "engine_changed"):
        state, fix = "error", reason
    elif reason == "manual_section":
        # раздел сайта, куда сами мы не ставим: клиент передал подключение помощнику = ждем его,
        # до тех пор публикует клиент
        state = "developer_pending" if site.publish_handoff in ("agent", "developer") else "manual"
    elif reason in ("place_unknown", "no_access"):
        state = "developer_pending" if site.publish_handoff in ("agent", "developer") else "action_required"
        fix = "dns_pending" if _dns_pending(db, client_id, kind) else reason
    else:  # причина, которой этот модуль не знает: клиенту показываем действие, код отдаем как есть
        state, fix = "action_required", reason
    return {"state": state, "kind": kind, "reason": reason, "fix": fix, "handoff": site.publish_handoff,
            "handoff_at": _iso(site.publish_handoff_at), "blog_place": site.blog_place, "blog_url": site.blog_url}


def set_handoff(db: Session, client_id, user_id, mode: str | None) -> dict:
    """Запомнить, кому клиент передал подключение (agent, developer, later), None сбрасывает. Подключением это не
    считается. PublishConnectionError: bad_mode 422, no_site 409, service_hold 409 (удаление, закрытый клиент)."""
    if mode is not None and mode not in HANDOFFS:
        raise PublishConnectionError("bad_mode", 422)
    if service_hold.is_held(db, client_id, service_hold.FULL):
        db.rollback()
        raise PublishConnectionError("service_hold", 409)
    site = db.scalar(select(Site).where(Site.client_id == client_id).with_for_update())
    if site is None:
        db.rollback()
        raise PublishConnectionError("no_site", 409)
    site.publish_handoff = mode
    site.publish_handoff_at = None if mode is None else now()
    db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role="client", action="publish.handoff",
                    detail={"mode": mode}))
    db.commit()
    return status(db, client_id)


def _check_repo(db, client_id, user_id, checker) -> dict:
    try:
        _, transient = repo_access.recheck(db, checker, client_id, user_id)
    except repo_access.ConnectError as e:
        return {"ran": False, "kind": "repo", "error": e.code, "problem": None}
    return {"ran": True, "kind": "repo", "error": None, "problem": transient}


def _check_wordpress(db, client_id, user_id, checker) -> dict:
    try:
        wp_credentials.recheck(db, checker, client_id, user_id)
    except wp_credentials.ConnectError as e:
        return {"ran": False, "kind": "wordpress", "error": e.code, "problem": None}
    return {"ran": True, "kind": "wordpress", "error": None, "problem": None}


def _check_blog(db, client_id, user_id, resolver, blog, site) -> dict:
    """Та же логика, что у POST /api/blog/check: слот, ограничение частоты, проверка DNS и владения."""
    from echo_api import blog_routes  # слоты проверок общие с маршрутом блога

    def result(error=None, ran=False):
        return {"ran": ran, "kind": "blog", "error": error, "problem": None}

    if site is not None and site.blog_place == "path":
        return result("place_path")  # ответ «В разделе моего сайта»: блог на поддомене не проверяем (решение 768)
    if not blog_routes._slots.acquire(blocking=False):
        return result("busy")
    try:
        if not blog_mod.allow_check(db, blog):
            return result("rate_limited")
        try:
            blog_mod.run_check(db, blog, resolver, user_id)
            db.commit()
        except blog_mod.BlogError as e:
            db.rollback()
            return result(e.code)
        except IntegrityError:  # то же имя подтвердил другой клиент между проверкой и записью
            db.rollback()
            return result("host_taken")
    finally:
        blog_routes._slots.release()
    return result(ran=True)


def check(db: Session, client_id, user_id, *, repo_checker, wp_checker, blog_resolver) -> dict:
    """Кнопка «Проверить подключение»: живая проверка того, что уже сохранено, затем статус. Какой доступ проверять,
    выбирается в том же порядке, что у публикатора: WordPress, репозиторий, блог на поддомене. Тильда и «нет доступа»:
    живой проверки нет (ran false). Ошибка отдельной проверки (rate_limited, busy, код проверки) ответ не роняет, она
    лежит в check.error; сбой ключа шифрования (KeyUnavailable) идет наружу, как у существующих маршрутов."""
    site = _site(db, client_id)
    target = site_target(db, client_id) if site is not None else {"kind": None}
    live = {"ran": False, "kind": None, "error": None, "problem": None}
    wp_row = wp_credentials.get(db, client_id)
    repo_row = repo_access.get(db, client_id)
    blog = blog_mod.get(db, client_id)
    if target["kind"] == "tilda" or site is None:
        pass
    elif wp_row is not None and wp_row.status != "revoked":
        live = _check_wordpress(db, client_id, user_id, wp_checker)
    elif repo_row is not None and repo_row.status != "revoked":
        live = _check_repo(db, client_id, user_id, repo_checker)
    elif blog is not None and blog.enabled:
        live = _check_blog(db, client_id, user_id, blog_resolver, blog, site)
    return {**status(db, client_id), "check": live}
