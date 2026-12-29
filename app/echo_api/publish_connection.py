"""Единый честный статус «подключена ли автоматическая публикация статей на сайт клиента» (экран «Статьи», кабинет).

Основа одна: `publishing.live.site_target` (то же правило, что у публикатора, без обращения к сайту и без ключей).
Здесь оно сводится к пяти клиентским состояниям плюс одному служебному:

- connected: канал рабочий; статьи выходят сами, только если не мешают `publisher` и `merge` ниже (иначе клиент видит
  «Подключено», а не «Автопубликация доступна», решение 911);
- action_required: нужно действие клиента (`fix` говорит какое);
- developer_pending: клиент передал подключение агенту или разработчику, ждем их;
- team_pending: доступ есть, остальное делает Echo AI, клиенту делать нечего;
- manual: статьи клиент ставит в раздел сайта сам (ручная публикация);
- error: доступ перестал работать или спорит с ответом клиента; `fix` называет способ исправления.

Блог на поддомене, у которого владение подтверждено, а последняя проверка нашла помеху адресу (`dns_status` problem),
тоже не connected: посетитель его не откроет (решение 1411). Помеха у клиента: error с fix `blog_dns`; только на нашей
стороне: team_pending с причиной `blog_address`. Публикатор при этом работает как раньше, меняется только ответ людям.

Служебное: action_required с fix `no_site`, когда у клиента нет сайта.

Что мешает статьям выходить самим даже при connected (поручение владельца 18.12, пункт 8): `publisher` (on, off: таймер
публикатора не запускался дольше 30 минут, hold: запрет после восстановления базы) и `merge` у репозитория (auto: PR
статьи сливаем мы по согласию клиента, manual: сливает владелец сайта). `checkable`: есть ли сохраненный доступ, который
проверяет кнопка «Проверить подключение»; нет, кнопки нет. `tilda_ready`: учетка Echo AI для Тильды объявлена на сервере
(ECHO_TILDA_SERVER=on); нет, кабинет говорит, что в Тильду сами мы пока не публикуем, и главным действием предлагает
блог на поддомене. `format_wait`: только при причине `format_pending`, чего ждет формат статьи (study, confirm, article,
team, `repo_access.format_wait`): при confirm и article ход за клиентом, и «от вас ничего не нужно» было бы неправдой.
`blog_host`: имя работающего блога на поддомене, куда бы ни шли новые статьи: сайт мог стать WordPress уже после блога
(№1206, замечания 54 и 55).

Правило честности: сохраненный адрес блога подключением не считается (раздел сайта без доступа = manual), подключено
только то, что `site_target` признал рабочим. Кнопка «Проверить подключение» (`check`) перечитывает сохраненный доступ
живой проверкой и отдает свежий статус, не дожидаясь первой статьи.

Пароли, токены и ответы чужих сервисов сюда не попадают: в ответе только коды причин.
"""
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import blog as blog_mod
from echo_api import blog_dns, client_rows, repo_access, service_hold, wp_credentials
from echo_api.config import get_settings
from echo_api.models import AuditLog, ClientBlog, PublisherGuard, RepoAccess, Site, WpCredential, now
from echo_api.publishing.live import site_target

HANDOFFS = ("agent", "developer", "later")
STATES = ("connected", "action_required", "developer_pending", "team_pending", "manual", "error")
# публикатор запускается таймером раз в 5 минут (ops/systemd/echo-publisher.timer): без запуска дольше этого срока
# кабинет не обещает, что статьи выйдут сами (решение 911, пункт 8 поручения владельца 18.12)
PUBLISHER_STALE = timedelta(minutes=30)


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
    return client_rows.one(db, Site, client_id)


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


def _blog_problem(db: Session, client_id, kind: str) -> str | None:
    """Мешает ли что-то открыть подтвержденный блог по последней проверке: client, исправляет клиент; team, только мы;
    None, помехи нет или нет данных."""
    blog = blog_mod.get(db, client_id) if kind == "blog" else None
    if blog is None or blog.dns_status != "problem":
        return None
    found = set(blog.dns_problems or ())
    return "team" if found and found <= blog_dns.TEAM_PROBLEMS else "client"


def publisher_state(db: Session) -> str:
    """Работает ли публикатор (без ключей и без обращения к серверу): hold, действует запрет после восстановления базы
    (решение 86); off, публикатор не запускался ни разу или дольше PUBLISHER_STALE (таймер выключен или сервис стоит);
    on, запускался недавно."""
    g = db.scalar(select(PublisherGuard).where(PublisherGuard.id == 1))
    if g is None:
        return "off"  # публикатор еще ни разу не запускался
    if g.hold_since is not None:
        return "hold"
    last = g.last_run_at
    if last is None:
        return "off"
    if last.tzinfo is None:
        last = last.replace(tzinfo=now().tzinfo)
    return "on" if now() - last <= PUBLISHER_STALE else "off"


def _blog_host(db: Session, client_id) -> str | None:
    """Имя подтвержденного и включенного блога."""
    row = blog_mod.get(db, client_id)
    return row.host if row is not None and row.enabled and row.verified_at is not None else None


def _checkable(db: Session, client_id, site: Site | None, kind: str | None) -> bool:
    """Есть ли что проверять кнопкой «Проверить подключение»: тот же выбор, что у check(); без сохраненного доступа
    кнопку не показываем (поручение владельца 18.12, пункт 5: не «Проверять нечего»)."""
    if site is None or kind == "tilda":
        return False
    wp_row = wp_credentials.get(db, client_id)
    if wp_row is not None and wp_row.status != "revoked":
        return True
    repo_row = repo_access.get(db, client_id)
    if repo_row is not None and repo_row.status != "revoked":
        return True
    blog = blog_mod.get(db, client_id)
    return blog is not None and blog.enabled and site.blog_place != "path"


def _merge(db: Session, client_id, kind: str | None) -> str | None:
    """Только у сохраненного доступа к репозиторию: auto, клиент разрешил нам сливать PR статей; manual, PR сливает
    владелец сайта сам."""
    row = repo_access.get(db, client_id) if kind == "repo" else None
    if row is None or row.status == "revoked":
        return None  # доступа к репозиторию нет: и сливать нечего
    return "auto" if repo_access.auto_merge_on(row) else "manual"


def states(db: Session, client_ids, dns: set | None = None, formats: dict | None = None) -> dict:
    """{client_id: state} списком: то же правило `status`, но строки всех клиентов прочитаны заранее, поэтому число
    запросов от числа клиентов не зависит. Сбой у одного клиента не роняет остальных: у него None. dns: сюда кладем
    клиентов, у которых блог заведен и осталась запись домена. formats: {client_id: confirm|article}, где формат статей
    ждет клиента, хотя состояние team_pending (Issue #1802)."""
    out, publisher = {}, publisher_state(db)
    with client_rows.reading(db, client_ids, Site, WpCredential, RepoAccess, ClientBlog):
        for cid in client_ids:
            try:
                got = status(db, cid, publisher)
                out[cid] = got["state"]
                if dns is not None and got["fix"] == "dns_pending":
                    dns.add(cid)
                if formats is not None and got["format_wait"] in ("confirm", "article"):
                    formats[cid] = got["format_wait"]
            except Exception:  # noqa: BLE001 - одна строка списка не должна ронять остальные
                db.rollback()
                out[cid] = None
    return out


def status(db: Session, client_id, publisher: str | None = None) -> dict:
    """Единый статус подключения (формат: docs в модуле). Без обращения к сайту клиента. publisher: уже прочитанное
    состояние публикатора (`states`)."""
    site = _site(db, client_id)
    publisher = publisher or publisher_state(db)
    if site is None:
        return {"state": "action_required", "kind": None, "reason": "no_site", "fix": "no_site", "handoff": None,
                "handoff_at": None, "blog_place": None, "blog_url": None, "publisher": publisher, "merge": None,
                "checkable": False, "tilda_ready": get_settings().tilda_server, "format_wait": None,
                "blog_host": None}
    target = site_target(db, client_id)
    kind, reason = target["kind"], target["reason"]
    fix = None
    if target["ready"]:
        blocked = _blog_problem(db, client_id, kind)
        if blocked == "client":
            state, fix = "error", "blog_dns"
        elif blocked == "team":
            state, reason = "team_pending", "blog_address"
        else:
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
            "handoff_at": _iso(site.publish_handoff_at), "blog_place": site.blog_place, "blog_url": site.blog_url,
            "publisher": publisher, "merge": _merge(db, client_id, kind),
            "checkable": _checkable(db, client_id, site, kind), "tilda_ready": get_settings().tilda_server,
            "blog_host": _blog_host(db, client_id),
            "format_wait": (repo_access.format_wait(repo_access.get(db, client_id))
                            if reason == "format_pending" else None)}


def set_handoff(db: Session, client_id, user_id, mode: str | None) -> dict:
    """Запомнить, кому клиент передал подключение (agent, developer, later), None сбрасывает. Подключением это не
    считается. PublishConnectionError: bad_mode 422, no_site 409, service_hold 409 (удаление, закрытый клиент)."""
    if mode is not None and mode not in HANDOFFS:
        raise PublishConnectionError("bad_mode", 422)
    if service_hold.is_held(db, client_id, service_hold.FULL):
        db.rollback()
        raise PublishConnectionError("service_hold", 409)
    repo_access.hold_place(db, client_id, user_id)
    site = db.scalar(select(Site).where(Site.client_id == client_id).with_for_update()
                     .execution_options(populate_existing=True))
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
        _, transient = wp_credentials.recheck(db, checker, client_id, user_id)
    except wp_credentials.ConnectError as e:
        return {"ran": False, "kind": "wordpress", "error": e.code, "problem": None}
    return {"ran": True, "kind": "wordpress", "error": None, "problem": transient}


def check_blog(db, client_id, user_id, resolver, blog, site) -> dict:
    """Та же логика, что у POST /api/blog/check: слот, ограничение частоты, проверка DNS и владения."""
    from echo_api import blog_routes  # слоты проверок общие с маршрутом блога

    def result(error=None, ran=False):
        return {"ran": ran, "kind": "blog", "error": error, "problem": None}

    if site is not None and site.blog_place == "path":
        return result("place_path")  # ответ «В разделе моего сайта»: блог на поддомене не проверяем (решение 768)
    if not blog_routes._slots.acquire(blocking=False):
        return result("busy")
    try:
        started = blog_mod.allow_check(db, blog)
        if started is None:
            return result("rate_limited")
        try:
            blog_mod.run_check(db, blog, resolver, user_id, started)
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
        live = check_blog(db, client_id, user_id, blog_resolver, blog, site)
    return {**status(db, client_id), "check": live}
