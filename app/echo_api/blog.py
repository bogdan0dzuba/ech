"""Блог клиента на поддомене: настройки, подтверждение владения, выгрузка для доставки (Issue #323, решение 90).

Правила и схема: docs/CLIENT-BLOG.md. Модуль без обращений к сети: DNS проверяет echo_api.blog_dns (подменяемый
резолвер), страницы собирает генератор site/client-blog.mjs в Actions. В выгрузку (`export`) попадает только то, что
публично; из ПДн только имя клиента как название блога (оно публикуется на страницах): имя поддомена, название блога,
описание, номер счетчика Метрики, карта «slug -> sha256» вышедших статей и адрес нашего сервера. Тексты статей блога
отдает отдельная выгрузка одного клиента (`articles`, Issue #620): html статьи из базы, тот же, что видел клиент
в карточке и что уходит в WordPress, поэтому страница блога не зависит от файла в репозитории содержимого
и второго разборщика Markdown.
"""
import hashlib
import json
import os
import re
import secrets
import sys
from datetime import datetime, timedelta
from ipaddress import IPv4Address, ip_address

from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from echo_api import blog_dns, client_rows, service_topics
from echo_api.models import AuditLog, Client, ClientBlog, Publication, Site, now

# адрес сервера Echo AI (docs/dns-beget.md); ECHO_BLOG_IP заменяет его только другим IPv4
SERVER_IP = "159.194.252.11"
OWN_DOMAIN = "echo-ai.tech"
CHECK_INTERVAL = 10  # секунд между проверками DNS одного клиента
_LABEL = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f<>]")

HOST_ERRORS = ("bad_host", "host_not_subdomain", "host_reserved", "host_taken")


class BlogError(Exception):
    """code: короткий код ответа кабинета (ошибки одной формы {"error": код})."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def server_ip() -> str:
    raw = os.getenv("ECHO_BLOG_IP", "").strip()
    if not raw:
        return SERVER_IP
    try:
        return str(IPv4Address(raw))
    except ValueError:
        return SERVER_IP  # неверное значение не должно уводить клиентов на чужой адрес


def cname_enabled() -> bool:
    """Показывать клиенту основной путь «одна запись CNAME» (решение 129). Выключено, пока в нашей зоне нет
    подстановочной записи `*.b.echo-ai.tech` и ее не проверили вживую: без нее запись клиента не получит адрес.
    Проверка DNS принимает CNAME независимо от флага, флаг меняет только то, что показывает кабинет."""
    return os.getenv("ECHO_BLOG_CNAME", "").strip().lower() in ("1", "true", "yes", "on")


def resolvers() -> tuple:
    raw = [x.strip() for x in os.getenv("ECHO_DNS_RESOLVERS", "").split(",") if x.strip()]
    good = []
    for item in raw:
        try:
            good.append(str(IPv4Address(item)))
        except ValueError:
            continue
    return tuple(good) or blog_dns.DEFAULT_RESOLVERS


def get_resolver() -> blog_dns.Resolver:
    """Зависимость FastAPI: в тестах подменяется на резолвер без сети."""
    return blog_dns.Resolver(resolvers())


# ---------- имя поддомена ----------


def site_domain(site_url: str) -> str:
    """Имя сайта клиента без схемы и без www: https://www.example.ru -> example.ru."""
    host = site_url.split("://", 1)[-1].split("/", 1)[0].split(":", 1)[0].lower().rstrip(".")
    return host[4:] if host.startswith("www.") else host


def normalize_host(raw: str, site_url: str) -> str:
    """Имя блога по тем же правилам, что у генератора (site/lib/client-blog.mjs, validateHost и parseClientConfig).

    Только метка (blog) дополняется доменом сайта клиента. Кириллица переводится в punycode. Принимается только
    поддомен сайта клиента: корень, www, IP-адрес, чужой домен и домен echo-ai.tech отклоняются."""
    value = (raw or "").strip().lower().rstrip(".")
    # до 240 знаков: к имени добавляется «_echo-blog.», а имя в запросе DNS не длиннее 253 знаков
    if not value or len(value) > 240 or any(c in value for c in "/:@ \t\r\n?#%\\"):
        raise BlogError("bad_host")
    domain = site_domain(site_url)
    if "." not in value:
        value = "%s.%s" % (value, domain)
    try:
        value = value.encode("idna").decode("ascii")
    except UnicodeError:
        raise BlogError("bad_host") from None
    labels = value.split(".")
    if value == OWN_DOMAIN or value.endswith("." + OWN_DOMAIN):
        raise BlogError("host_reserved")
    if len(value) > 240 or len(labels) < 3 or not all(_LABEL.match(x) for x in labels):
        raise BlogError("bad_host")
    try:
        ip_address(value)
    except ValueError:
        pass
    else:
        raise BlogError("bad_host")
    if labels[-1].isdigit() or labels[0] == "www":
        raise BlogError("bad_host")
    if not value.endswith("." + domain):
        raise BlogError("host_not_subdomain")
    return value


def clean_description(value) -> str:
    text = (value or "").strip()
    if len(text) > 160 or _CONTROL.search(text):
        raise BlogError("bad_description")
    return text


def clean_metrika(value) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not (isinstance(value, int) or re.fullmatch(r"[0-9]{4,12}", str(value))):
        raise BlogError("bad_counter")
    number = int(value)
    if not 1000 <= number < 10**12:
        raise BlogError("bad_counter")
    return number


# ---------- настройки ----------


# действия журнала, после которых у клиента новая запись домена
RECORD_ISSUED = ("blog_created", "blog_host_changed", "blog_enabled")
OVERDUE_AFTER = timedelta(hours=48)


def get(db: Session, client_id) -> ClientBlog | None:
    return client_rows.one(db, ClientBlog, client_id)


def verified_elsewhere(db: Session, host: str, client_id) -> bool:
    return db.scalar(
        select(ClientBlog.id).where(ClientBlog.host == host, ClientBlog.client_id != client_id,
                                    ClientBlog.verified_at.is_not(None))
    ) is not None


def new_indexnow_key() -> str:
    """Ключ IndexNow имени блога (Issue #39): 32 hex-знака, по протоколу публичный (файл {ключ}.txt в корне блога)."""
    return secrets.token_hex(16)


def guard_pages(db: Session, blog: ClientBlog | None, *, host: str | None = None, site_url: str | None = None) -> None:
    """Новый адрес блога (host) или сайта (site_url) снял бы работающий блог со всеми вышедшими страницами, и человек об
    этом не узнал бы (Issue #638, A12-07): blog_has_pages, сначала блог выключают явно, там это сказано. Строку блога
    вызывающий держит под блокировкой."""
    from echo_api.publishing.publisher import blog_export_rows

    if blog is None or not blog.enabled or blog.verified_at is None:
        return
    if site_url is not None:
        try:
            normalize_host(blog.host, site_url)
        except BlogError:
            pass  # имя блога не подходит новому сайту: выгрузка снимет блог
        else:
            return
    elif host == blog.host:
        return
    if blog_export_rows(db, blog.client_id, blog.host):
        raise BlogError("blog_has_pages")


def _hold(db: Session, client_id, user_id) -> None:
    """До строки блога: человек, клиент, сайт, как у PUT /api/site. Иначе журнал ждал бы клиента, уже держа блог,
    навстречу смене сайта, которая держит клиента и ждет блог (взаимная блокировка, ответ 500)."""
    from echo_api import repo_access  # не на уровне модуля: круг импортов

    repo_access.hold_place(db, client_id, user_id)


def _setup():
    from echo_api import site_setup  # не на уровне модуля: site_setup сам читает блог

    return site_setup


def _log(db: Session, client_id, user_id, action: str, host: str):
    db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role="client" if user_id else "system",
                    action=action, detail={"host": host}))


def version(blog: ClientBlog | None) -> str:
    """Версия настроек, которые показывал экран (решение 1429). Меняется со сменой имени, выключением, повторным
    включением (новый токен) и правкой любой настройки. Проверка DNS и подтверждение владения ее не меняют: они идут
    сами, пока человек правит описание."""
    if blog is None:
        return "none"
    parts = (blog.host, blog.enabled, blog.verify_token, blog.description, blog.metrika_id, blog.indexable)
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()[:16]


def save(db: Session, client: Client, site: Site | None, user_id, *, host, description, metrika_id,
         indexable, expected: str | None = None, allow_counter: bool = False) -> ClientBlog:
    """Создает или меняет настройки. Смена имени сбрасывает подтверждение владения и выдает новый токен.
    expected: версия с экрана; настройки с тех пор изменили: blog_changed, ничего не записано.
    Имя работающего блога с вышедшими статьями не меняется: blog_has_pages (guard_pages).
    allow_counter: у кнопки сказано, что на блог поставим счетчик сайта (`site_setup.allow_blog`)."""
    if site is None:
        raise BlogError("no_site")
    host = normalize_host(host, site.url)
    description = clean_description(description)
    counter = clean_metrika(metrika_id)
    if not isinstance(indexable, bool):
        raise BlogError("bad_indexable")
    if verified_elsewhere(db, host, client.id):
        raise BlogError("host_taken")
    _hold(db, client.id, user_id)
    blog = db.scalar(select(ClientBlog).where(ClientBlog.client_id == client.id).with_for_update()
                     .execution_options(populate_existing=True))
    if expected is not None and expected != version(blog):
        stored = blog and (blog.enabled, blog.host, blog.description, blog.metrika_id, blog.indexable)
        if stored != (True, host, description, counter, indexable):  # равны: повтор после потерянного ответа, это успех
            raise BlogError("blog_changed")
    guard_pages(db, blog, host=host)
    stamp = now()
    if blog is None:
        blog = ClientBlog(client_id=client.id, host=host, verify_token=secrets.token_hex(16),
                          indexnow_key=new_indexnow_key())
        db.add(blog)
        _log(db, client.id, user_id, "blog_created", host)
    elif blog.host != host:
        blog.host = host
        blog.verify_token = secrets.token_hex(16)  # прежний токен относился к другому имени
        blog.indexnow_key = new_indexnow_key()  # ключ IndexNow выдается на имя: новому имени новый ключ
        blog.verified_at = blog.verify_method = None
        blog.dns_status = blog.dns_problems = blog.dns_checked_at = None
        _log(db, client.id, user_id, "blog_host_changed", host)
    elif not blog.enabled:
        # повторное включение это новая заявка: доказательство прежней (в том числе оставленная запись) не годится
        blog.verify_token = secrets.token_hex(16)
        _log(db, client.id, user_id, "blog_enabled", host)
    blog.enabled = True
    blog.description, blog.metrika_id, blog.indexable = description, counter, indexable
    blog.updated_at = stamp
    db.flush()
    if allow_counter:
        _setup().allow_blog(db, client.id, user_id)
    return blog


def disable(db: Session, client: Client, user_id, *, expected: str | None = None,
            verified: bool | None = None) -> ClientBlog | None:
    """Блог выключен: выгрузка скажет «снять», подтверждение владения снимается и имя освобождается.
    expected, verified: версия настроек и подтверждение, которые показывал экран; действующий блог уже другой:
    blog_changed, он не тронут.
    populate_existing: строка могла быть прочитана сессией раньше, а подтверждение зафиксировано другим запросом."""
    _hold(db, client.id, user_id)
    blog = db.scalar(select(ClientBlog).where(ClientBlog.client_id == client.id).with_for_update()
                     .execution_options(populate_existing=True))
    if blog is None or not blog.enabled:
        return blog
    if (expected is not None and expected != version(blog)) or verified not in (None, blog.verified_at is not None):
        raise BlogError("blog_changed")
    blog.enabled = False
    blog.verified_at = blog.verify_method = None
    blog.dns_status = blog.dns_problems = blog.dns_checked_at = None
    blog.updated_at = now()
    _log(db, client.id, user_id, "blog_disabled", blog.host)
    db.flush()
    return blog


def disable_unverified(db: Session, client: Client, user_id) -> bool | None:
    """Выключает включенный блог, только если имя не подтверждено (проверка под блокировкой строки: подтверждение,
    пришедшее после чтения, не даст выключить работающий блог).
    None: блока нет или он выключен; False: подтвержден."""
    blog = db.scalar(select(ClientBlog).where(ClientBlog.client_id == client.id).with_for_update()
                     .execution_options(populate_existing=True))
    if blog is None or not blog.enabled:
        return None
    if blog.verified_at is not None:
        return False
    disable(db, client, user_id)
    return True


def allow_check(db: Session, blog: ClientBlog) -> datetime | None:
    """Не чаще одной проверки в CHECK_INTERVAL секунд на клиента (условный UPDATE, верно для нескольких процессов).
    Начало разрешенной проверки (оно же ее очередность для `run_check`) или None: еще рано."""
    started = db.scalar(
        update(ClientBlog)
        .where(
            ClientBlog.id == blog.id,
            (ClientBlog.dns_checked_at.is_(None))
            | (ClientBlog.dns_checked_at < func.now() - text("interval '%d seconds'" % CHECK_INTERVAL)),
        )
        .values(dns_checked_at=func.now()).returning(ClientBlog.dns_checked_at)
    )
    db.commit()
    return started


def run_check(db: Session, blog: ClientBlog, resolver, user_id, started: datetime) -> blog_dns.DnsCheck:
    """Проверка DNS и владения. Нет ответов резолверов: статус «нет данных» (None), ничего не «подтверждается».
    started: ответ `allow_check`. Проверка бывает длиннее предела частоты, и следующая начинается раньше ее конца:
    записывает итог только начатая последней, иначе старый ответ DNS подтвердил бы уже снятую запись."""
    db.refresh(blog)
    host, token = blog.host, blog.verify_token
    res = blog_dns.check_dns(host, server_ip(), token, resolver)
    # Пока шли запросы DNS (секунды), клиент мог сменить имя или выключить блог: тогда токен и имя уже другие, а
    # результат относится к прежним. Строка блокируется заново, результат пишется только для тех же имени и токена.
    _hold(db, blog.client_id, user_id)
    blog = db.scalar(select(ClientBlog).where(ClientBlog.id == blog.id).with_for_update()
                     .execution_options(populate_existing=True))
    if blog is None or blog.host != host or blog.verify_token != token or not blog.enabled:
        return res
    if blog.dns_checked_at is not None and blog.dns_checked_at > started:
        return res  # после нас начали (и, может быть, закончили) другую проверку: ее ответ свежее
    blog.dns_status = res.status
    blog.dns_problems = res.problems
    blog.dns_checked_at = now()
    if res.ownership and blog.enabled and blog.verified_at is None:
        if verified_elsewhere(db, blog.host, blog.client_id):
            raise BlogError("host_taken")
        blog.verified_at = now()
        blog.verify_method = res.method
        _log(db, blog.client_id, user_id, "blog_verified", blog.host)
        db.flush()
        _setup().on_blog_opened(db, blog.client_id)
    blog.updated_at = now()
    db.flush()
    return res


# ---------- что видит кабинет ----------


def issues(blog: ClientBlog, site: Site | None) -> list:
    """Расхождения, из-за которых блог не выпускается: адрес сайта сменили, и имя перестало быть его поддоменом."""
    found = []
    if site is None:
        found.append("no_site")
    else:
        try:
            normalize_host(blog.host, site.url)
        except BlogError:
            found.append("site_mismatch")
    return found


def _iso(value: datetime | None):
    return value.isoformat() if value else None


def records(blog: ClientBlog) -> dict:
    """Записи домена для кабинета. Запись cname (основной путь) только при включенном флаге; a и txt всегда: запасной
    путь для провайдеров без CNAME на этом имени и для уже подключенных блогов."""
    out = {
        "a": {"type": "A", "name": blog.host, "value": server_ip()},
        "txt": {"type": "TXT", "name": blog_dns.OWNERSHIP_PREFIX + blog.host,
                "value": blog_dns.OWNERSHIP_VALUE + blog.verify_token},
    }
    # подтвержденному через CNAME запись остается видна и при выключенном флаге
    if cname_enabled() or blog.verify_method == "cname":
        out = {"cname": {"type": "CNAME", "name": blog.host, "value": blog_dns.cname_target(blog.verify_token) + "."},
               **out}
    return out


def view(blog: ClientBlog | None, site: Site | None) -> dict:
    domain = site_domain(site.url) if site is not None else None
    if blog is None:
        return {"configured": False, "state": "not_configured", "version": version(None),
                "site_url": site.url if site else None,
                "suggested_host": "blog.%s" % domain if domain else None}
    found = issues(blog, site)
    if not blog.enabled:
        state = "disabled"
    elif blog.verified_at is None:
        state = "unverified"
    elif found:
        state = "blocked"
    else:
        state = "ready"
    return {
        "configured": True,
        "state": state,
        "version": version(blog),
        "enabled": blog.enabled,
        "host": blog.host,
        "site_url": site.url if site else None,
        "description": blog.description,
        "metrika_id": None if blog.metrika_id is None else str(blog.metrika_id),
        "indexable": blog.indexable,
        "records": records(blog),
        "primary_records": "cname" if cname_enabled() else "a_txt",
        "ownership": {"verified": blog.verified_at is not None, "verified_at": _iso(blog.verified_at),
                      "method": blog.verify_method},
        "dns": {"status": blog.dns_status, "problems": list(blog.dns_problems or []),
                "checked_at": _iso(blog.dns_checked_at)},
        "issues": found,
    }


# ---------- выгрузка для доставки (Actions через echo-ctl blog-export) ----------


def verification_codes(db: Session, client_id, site: Site | None) -> dict:
    """Коды подтверждения прав для главной страницы блога (Issue #499): те же, что у сайта клиента. Код Яндекса, пока
    он относится к нынешним адресу и подключению; когда уходит код Google, решает `google_site.current_tag`. Значения
    публичные: на сайте клиента они стоят открыто. Нет кода: пусто."""
    from echo_api import connections, google_site, webmaster
    from echo_api.yandex_api import UIN_RE

    if site is None:
        return {"yandex_verification": "", "google_verification": ""}
    conn = connections.get(db, client_id)
    # отключенный Яндекс прежний код не стирает: права по нему блог подтверждать не должен
    uin = (site.wm_uin or "") if conn is not None and conn.status != "revoked" else ""
    return {
        "yandex_verification": uin if UIN_RE.fullmatch(uin) and webmaster.host_matches(site) else "",
        "google_verification": google_site.current_tag(db, client_id, site.url),
    }


def overdue(db: Session, blog: ClientBlog | None) -> bool:
    """Запись домена не появилась за 48 часов с тех пор, как клиент получил ее (создал блог, сменил имя или включил
    заново). Нажатия «Проверить» этот отсчет не сдвигают. Не проверяли или DNS не ответил: нет данных, не «не
    появилась»."""
    if blog is None or not blog.enabled or blog.verified_at is not None or blog.dns_status is None:
        return False
    since = db.scalar(select(func.max(AuditLog.created_at)).where(
        AuditLog.client_id == blog.client_id, AuditLog.action.in_(RECORD_ISSUED)))
    return since is not None and now() - since >= OVERDUE_AFTER


def opens(db: Session, blog: ClientBlog | None) -> bool:
    """Страница статьи этого блога открывалась по https после нынешнего подтверждения домена (живая проверка
    публикатора). False: такой проверки еще не было (нет данных)."""
    from echo_api.publishing.publisher import blog_target, fit_target

    if blog is None or not blog.enabled or blog.verified_at is None:
        return False
    return db.scalar(select(Publication.id).where(
        Publication.client_id == blog.client_id, Publication.channel == "site", Publication.mode == "auto",
        Publication.status == "published", Publication.target == fit_target(blog_target(blog.host)),
        Publication.published_at >= blog.verified_at).limit(1)) is not None


def card(db: Session, blog: ClientBlog | None, site: Site | None) -> dict:
    """Ответ кабинету: настройки (`view`) и то, что читается из базы по клиенту."""
    out = view(blog, site)
    return {**out, "record_overdue": overdue(db, blog), "opens_https": out["state"] == "ready" and opens(db, blog)}


def blog_title(client: Client) -> str:
    """Название блога: имя клиента в пределах правил генератора (до 80 знаков, без угловых скобок и управляющих)."""
    title = _CONTROL.sub("", client.name or "").strip()[:80].strip()
    return title or client.slug


def export(db: Session, slug: str) -> tuple[dict, int]:
    """(выгрузка, код выхода). 0: ready или disabled; 3: выгружать нечего (причина в reason). Секретов и ПДн нет."""
    from echo_api import dzen_setup
    from echo_api.publishing.publisher import blog_export_state

    if not _SLUG.match(slug or ""):
        return {"state": "not_ready", "reason": "bad_slug"}, 3
    client = db.scalar(select(Client).where(Client.slug == slug))
    blog = get(db, client.id) if client else None
    if client is None or blog is None:
        return {"state": "not_ready", "reason": "no_blog"}, 3
    base = {"schema": 1, "client_id": client.slug, "host": blog.host}
    if not blog.enabled:
        return {**base, "state": "disabled"}, 0
    site = db.scalar(select(Site).where(Site.client_id == client.id))
    if blog.verified_at is None:
        return {**base, "state": "not_ready", "reason": "not_verified"}, 3
    if issues(blog, site):
        return {**base, "state": "not_ready", "reason": "site_mismatch"}, 3
    approved, data = blog_export_state(db, client.id, blog.host)
    return {
        **base,
        "state": "ready",
        "name": blog_title(client),
        "site_url": site.url,
        "description": blog.description,
        "metrika_id": "" if blog.metrika_id is None else str(blog.metrika_id),
        **verification_codes(db, client.id, site),
        "zen_verification": dzen_setup.tag_code(db, client.id, blog.host),
        "indexable": blog.indexable,
        # файл ключа IndexNow кладется в корень только индексируемого блога и только с выданным ключом (Issue #39)
        "indexnow_key": (blog.indexnow_key or "") if blog.indexable else "",
        "approved": approved,
        "data": data,  # подпись статей: доставка не собирает заново блог, где ничего не сменилось (Issue #634)
        "ip": server_ip(),
    }, 0


class ExportBlocked(Exception):
    """Выгрузка блогов запрещена: база восстановлена или запрет публикатора действует (Issue #622, A12-03)."""


def _check_blocked(db: Session) -> None:
    from echo_api.publishing import restore_guard

    reason = restore_guard.publish_block(db)
    if reason:
        raise ExportBlocked(reason)


def export_all(db: Session) -> dict:
    """Выгрузка для доставки по всем клиентам с настройками блога (решение 90): {schema: 2, items: [...]}.
    Доставка берет весь список разом: имя клиента на вход workflow не подается (журнал Actions публичный, решение 83),
    а привязки клиентов не из списка готовых снимаются (смена имени или сайта, удаление клиента, выключение).
    При запрете публикатора или смене опознания базы (восстановление из копии) отказ ExportBlocked: выгрузка из
    восстановленной базы сняла бы блоги, вышедшие после копии, еще до решения человека (Issue #622, решение
    1259)."""
    _check_blocked(db)
    query = select(Client.slug).join(ClientBlog, ClientBlog.client_id == Client.id).order_by(Client.slug)
    slugs = db.scalars(query).all()
    # клиента могли удалить между запросами: такой элемент (без client_id) пропускается
    items = [d for d, _ in (export(db, slug) for slug in slugs) if "client_id" in d]
    return {"schema": 2, "items": items}


ARTICLES_MAX = 2000  # статей в выгрузке одного блога; больше: отказ (генератор и так ограничивает сборку 5000 файлами)


def _moscow_day(moment: datetime | None) -> str | None:
    from echo_api.site_health import MSK

    return None if moment is None else moment.astimezone(MSK).date().isoformat()


def articles(db: Session, slug: str) -> tuple[dict, int]:
    """(выгрузка текстов статей блога клиента, код). 0: блог готов (state ready); 3: выгружать нечего (не готов,
    выключен, нет клиента или блога: причина в reason). Только статьи `blog_export_rows` (в блоге или ждут живой
    проверки) с html, чей хеш совпал с хешем при импорте (как перед отправкой у публикатора); несовпавшие
    не выгружаются, их число в `skipped`. Дата статьи: день, когда она вышла, по Москве, как в кабинете; пока живой
    проверки не было, день отправки. День календаря (`date` файла) не годится: статья могла выйти позже него."""
    from echo_api.publishing import page_call
    from echo_api.publishing.marker import sha256_text
    from echo_api.publishing.publisher import Publisher, blog_export_rows

    data, code = export(db, slug)
    if code != 0 or data.get("state") != "ready":
        return {"schema": 1, "state": "not_ready", "reason": data.get("reason") or data.get("state") or "no_blog"}, 3
    client = db.scalar(select(Client).where(Client.slug == slug))
    rows = blog_export_rows(db, client.id, data["host"])
    if len(rows) > ARTICLES_MAX:
        raise ValueError("статей блога больше %d" % ARTICLES_MAX)
    items, skipped = [], 0
    offers = service_topics.ids(db, client.id, [art for art, _ in rows])
    for art, pub in rows:
        if sha256_text(art.html or "") != art.html_sha256:
            skipped += 1  # текст в базе изменен мимо импорта: не согласованная версия, в блог не идет
            continue
        # markdown нужен ленте Дзена (docs/research/dzen-rss.md): только сверенный с согласованным html, иначе пусто
        items.append({"markdown": Publisher._markdown(art, ())[0], "slug": art.slug,
                      "title": art.title, "description": art.meta_description or "",
                      "date": _moscow_day(pub.published_at) or _moscow_day(pub.attempt_started_at)
                      or _moscow_day(art.publish_after),
                      # подписи клиента: первая на странице, вторая только в ленте Дзена (page_call.py)
                      "call": page_call.as_html(page_call.went(pub)["site"]),
                      "feed_call": page_call.as_html(pub.feed_call_text),
                      "html": art.html, "sha256": art.content_sha256, "segment": art.segment,
                      "service": art.id in offers})  # страница услуги: в ленту Дзена не идет
    return {"schema": 1, "state": "ready", "client_id": client.slug, "items": items, "skipped": skipped}, 0


def blog_channel_for(db: Session, client_id):
    """Канал публикации «блог» для клиента с подтвержденным и согласованным именем, иначе None.

    Подключено к LiveSource публикатора (Issue #513, решение 120): WordPress с живым подключением блог не заменяет."""
    from echo_api.publishing.channels import BlogChannel

    blog = get(db, client_id)
    if blog is None or not blog.enabled or blog.verified_at is None:
        return None
    site = client_rows.one(db, Site, client_id)
    if issues(blog, site):
        return None
    return BlogChannel(blog.host)


def main(argv=None) -> int:
    """python -m echo_api.blog export-all: выгрузка по всем клиентам, JSON одной строкой в stdout, код 0.
    python -m echo_api.blog export <slug клиента>: один клиент; код 0, 3 (нечего выгружать). Код 2: аргументы.
    python -m echo_api.blog articles <slug клиента>: тексты статей блога клиента (Issue #620);
    код 0, 3 (блог не готов).
    Код 4 у всех команд: запрет публикатора или смена опознания базы (Issue #622): в stdout ничего, доставка ничего
    не меняет."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv != ["export-all"] and not (len(argv) == 2 and argv[0] in ("export", "articles")):
        print("использование: python -m echo_api.blog export-all | export <slug клиента> | articles <slug клиента>",
              file=sys.stderr)
        return 2
    from echo_api.database import session_factory

    try:
        with session_factory()() as db:
            if argv == ["export-all"]:
                data, code = export_all(db), 0
            else:
                _check_blocked(db)
                data, code = (export if argv[0] == "export" else articles)(db, argv[1])
    except ExportBlocked as e:
        print("выгрузка блогов остановлена: %s (запрет публикатора после восстановления базы, docs/BACKUP.md)" % e,
              file=sys.stderr)
        return 4
    print(json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    return code


if __name__ == "__main__":
    sys.exit(main())
