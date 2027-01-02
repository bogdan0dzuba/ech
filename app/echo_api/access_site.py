"""Сайт клиента по ссылке сотрудника: блок «Сайт» страницы /access-link и его маршруты (решение 1325).

WordPress: человек ставит плагин Echo AI Connect и нажимает «Разрешить» у себя в админке. Плагин создает отдельного
пользователя с ролью «Автор» и возвращает браузер на обычный адрес /api/connections/wordpress/callback; state подписан
и привязан к приглашению и к этому браузеру. Права, шифрование и проверка на сайте те же, что у кабинета
(`wp_credentials`). Работающий доступ ссылка не заменяет.

Тильда, Битрикс и другие: доступа к сайту мы не просим, показываем готовый код и запись домена для блога. Код и запись и
так видны всем (исходный текст страницы, DNS), секретов в них нет. Проверка по кнопке та же, что в кабинете.
"""
import logging
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import access_invites as invites
from echo_api import auth_service as svc
from echo_api import (
    blog,
    blog_sweep,
    connections,
    crypto,
    domain_names,
    google_site,
    publish_connection,
    repo_access,
    service_hold,
    site_check,
    site_setup,
)
from echo_api import wp_authorize as wa
from echo_api import wp_credentials as wpc
from echo_api import yandex_oauth as y
from echo_api.auth_routes import _peek_ref, nonce_cookie, put_cookie
from echo_api.config import Settings, get_settings
from echo_api.database import get_db
from echo_api.models import Client, Membership, Site
from echo_api.publishing.live import site_target
from echo_api.wp_routes import BeginError, begin, drop_issued, outcome

log = logging.getLogger("echo_api.access")
subrouter = APIRouter(prefix="/access-link/site")

# Те же шаги, что в кабинете (web/src/siteSetup.ts, codeSteps): совпадение проверяет test_access_site.
CODE_STEPS = {
    "tilda": (
        "Откройте проект в Тильде, затем «Настройки сайта».",
        "В разделе «Вставка кода» найдите «HTML-код для вставки внутрь HEAD» и нажмите «Редактировать код». Если "
        "такого раздела нет, посмотрите в разделе «Еще».",
        "Вставьте код в конец, ничего не удаляя, и сохраните.",
        "Опубликуйте все страницы: без этого код на сайте не появится.",
    ),
    "bitrix": (
        "Откройте админку сайта, затем «Настройки», «Настройки продукта», «Сайты», «Шаблоны сайтов» и шаблон, который "
        "стоит на сайте.",
        "В тексте шаблона (файл header.php) найдите строку </head>.",
        "Вставьте код прямо перед ней и сохраните. Прежний текст не удаляйте.",
        "Очистите кэш сайта. Если не уверены, отправьте задание тому, кто ведет сайт: ошибка в шаблоне видна на всех "
        "страницах.",
    ),
    "other": (
        "Найдите в настройках сайта место для своего кода в шапке страниц (его называют «код в head»).",
        "Вставьте код и сохраните. Код должен попасть на все страницы.",
        "Если такого места нет, отправьте задание тому, кто ведет сайт.",
    ),
    "static": (
        "Откройте в исходниках сайта общий шаблон страниц: файл, где есть </head>.",
        "Вставьте код прямо перед </head>.",
        "Соберите и выложите сайт как обычно.",
    ),
}


# Причины настройки (`site_setup.needs`), которые закрывает администратор WordPress по той же ссылке
PLUGIN_NEEDS = ("install_plugin", "allow_plugin")
# доступ есть, а код на сайт не встал. Мешает кэш: его чистит тот, кто ведет сайт, остальное разбирает сотрудник.
# reconnect_wordpress при работающем доступе: доступ вернули, а прохода еще не было, или пароль не читается у нас
PLUGIN_TROUBLE = ("plugin_blocked", "plugin_other_values", "code_not_visible", "reconnect_wordpress")
# причины, при которых мы еще смотрим сайт; вторые, только пока на сайте нет счетчика: они держат лишь Вебмастер или
# чтение главной, а не счетчик
CHECKING = ("counter_unknown",)
CHECKING_CODE = ("add_webmaster", "site_closed", "grant_webmaster", "webmaster_limit", "webmaster_other_code")
# счетчика на сайте нет, а следующий шаг за сотрудником: какой счетчик брать, наш запрос или доступ в репозитории.
# Разрешения Яндекса добавляет `_staff`, если карточка Яндекса их у клиента не просит
STAFF_CODE = ("choose_counter", "create_counter", "counter_failed", "counter_maybe", "counter_shared",
              "foreign_counter", "counter_in_other_project", "counter_no_access", "approve_repo_pr", "reconnect_repo",
              "site_no_https")
COUNTER_GRANTS = ("write_consent", "grant_counter_write")  # счетчик не выбран: без них его не создать
# разрешения, которых ждет настройка сайта
GRANTS = (*COUNTER_GRANTS, "grant_webmaster", "grant_counter_reading", "grant_counter_goals")
# счетчик работает, а сайт в Вебмастере сам не подтвердится: разбирает сотрудник
STAFF_TAG = ("webmaster_limit", "webmaster_other_code", "grant_webmaster", "write_consent")
# почему шаг за сотрудником, словами страницы (`staffCode` в access_page): причина настройки -> вид
WHY = {"choose_counter": "choose", "counter_no_access": "no_access", "site_no_https": "no_https",
       **dict.fromkeys(COUNTER_GRANTS, "grant"),
       **dict.fromkeys(("foreign_counter", "counter_maybe", "counter_shared", "counter_in_other_project"), "taken")}
WHY_TAG = {"webmaster_limit": "limit", "webmaster_other_code": "other_code", "grant_webmaster": "grant",
           "write_consent": "grant", "site_no_https": "no_https"}


class Secret(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=32, max_length=80)


class Folder(Secret):
    path: str = Field(default="", max_length=200)  # папка, где стоит WordPress, если человек ее назвал


def extendable(db: Session, client_id) -> bool:
    """Доступ к Яндексу дан по ссылке и работает, а разрешения клиента не хватает: его ждет настройка сайта либо сайт
    не подтвержден в Вебмастере, а добавлять его клиент не разрешал (кнопки кабинета ответят write_consent_required)."""
    conn, site = connections.get(db, client_id), site_setup.site_of(db, client_id)
    if conn is None or conn.status != "active" or not conn.delegated_domain or site is None:
        return False
    setup = site_setup.view(db, client_id)
    if setup["status"] == "active" and any(n["code"] in GRANTS for n in setup["needs"]):
        return True
    return conn.write_consent_at is None and (site.webmaster_host_id is None
                                              or site.wm_state in ("NONE", "VERIFICATION_FAILED"))


def yandex_asks(db: Session, link: dict) -> bool:
    """Карточка Яндекса на странице этой ссылки просит недостающее разрешение, и клиент на просьбу еще не ответил."""
    return link["steps"]["yandex"]["status"] in ("pending", "waiting") and extendable(db, link["client_id"])


def login_helps(db: Session, client_id) -> bool:
    """Поможет ли клиенту войти в Яндекс еще раз. Нет: он уже все разрешил, а Вебмастер отказал, и причину сначала
    смотрит сотрудник. Нужен новый вход: он выпустит новую ссылку, она попросит об этом прямо."""
    conn, setup = connections.get(db, client_id), site_setup.setup_of(db, client_id)
    needs = {n["code"] for n in setup.needs} if setup is not None and setup.status == "active" else set()
    refused = "grant_webmaster" in needs and needs.isdisjoint(COUNTER_GRANTS)  # разрешение на счетчик вход даст
    return not (refused and conn is not None and conn.write_consent_at is not None
                and "webmaster:verify" in conn.scopes.split())


def page_state(db: Session, client_id, link: dict | None = None) -> dict | None:
    """Для страницы клиента: {wordpress, code, dns}, каждого может не быть (None). review: сотрудник еще не подтвердил,
    что доступ дал клиент. checking: настройка идет, что понадобится от человека, пока неизвестно. Оба значат «страница
    обновится сама». None: показывать нечего."""
    data = site_setup.view(db, client_id)
    if data["site"] is None or data["held"]:
        return None
    data["needs"] = [n for n in data["needs"] if n["code"] not in site_setup.STAFF_NEEDS]
    looking: tuple[str, ...] = CHECKING_CODE
    if data["steps"]["counter"]:
        looking = (*looking, "write_consent")  # счетчик выбран: согласие нужно только Вебмастеру
    asks = link is not None and yandex_asks(db, link)
    out: dict = {"wordpress": _wordpress(db, client_id, data), "code": _code(data, asks),
                 "dns": _dns(db, client_id, data)}
    running = data["status"] == "active" and data["yandex"]
    out["review"] = running and any(n["code"] == "check_account" for n in data["needs"])
    _google(db, client_id, data, out)
    # где код вставляет человек, о работающем коде и о первом проходе уже сказал _code
    out["checking"] = (running and (data["channel"] not in CODE_STEPS or not out["code"])
                       and all(n["code"] in CHECKING or n["code"] in looking and not data["steps"]["code"]
                               for n in data["needs"])
                       and not all(data["steps"][k] for k in ("code", "webmaster")))
    # настройка за 30 дней не закончилась и больше не смотрит: «дальше все сделаем мы» неправда
    out["stopped"] = data["status"] == "expired" and data["yandex"]
    return out if any(out.values()) else None


def _google(db: Session, client_id, data: dict, out: dict) -> None:
    """Код подтверждения Google (`google_site`), если его вставляет человек. Код счетчика тоже ждет вставки: отдаем
    одним куском, чтобы на сайт не заходили дважды."""
    steps, found = CODE_STEPS.get(data["channel"], CODE_STEPS["other"]), google_site.view(db, client_id)
    out["google"] = None
    if found["need"] != "install_code" or not found["tag"] or data["channel"] == "wordpress":
        return
    if out["code"] is not None and out["code"]["status"] == "ready":
        out["code"].update(text=found["tag"] + "\n" + out["code"]["text"], google=True)
    else:
        out["google"] = {"status": "ready", "text": found["tag"], "steps": list(steps)}


def _wordpress(db, client_id, data) -> dict | None:
    if data["channel"] != "wordpress":
        return None
    row = wpc.get(db, client_id)
    base = _install(row, data["site"])
    status = "connected" if row is not None and row.status == "active" else "pending"
    if status == "connected":  # доступ для статей есть, а счетчика через плагин на сайте еще нет
        status = next((n["code"] for n in data["needs"] if n["code"] in PLUGIN_NEEDS + PLUGIN_TROUBLE), status)
    again = row is not None and row.status == "needs_action"  # доступ был: плагин, скорее всего, на месте
    # tag: счетчик на сайте работает, плагину осталось поставить только код подтверждения Яндекса
    return {"status": status, "again": again, "tag": status in PLUGIN_TROUBLE and data["steps"]["code"],
            "upload_url": base + "/wp-admin/plugin-install.php?tab=upload",
            "settings_url": base + wa.PLUGIN_FILE + "?page=echo-ai-connect"}


def _install(row, site_url: str) -> str:
    """Адрес установки WordPress. Подкаталог известен из прежнего доступа к этому же сайту."""
    if row is not None and row.site_url and wpc.same_site(row.site_url, site_url):
        return row.site_url.rstrip("/")
    return site_url.rstrip("/")


STAFF_REASONS = ("metrika_silent", "other_site", "site_unknown")


def _staff(data, asks: bool) -> dict | None:
    """Шаг за сотрудником: {status, why, tag} или None. why: вид причины (`WHY`), его нет, если слов о ней у страницы
    нет. tag: счетчик работает, не хватает только подтверждения в Яндексе. asks: разрешения просит карточка Яндекса."""
    done = data["steps"]
    codes: tuple[str, ...] = STAFF_CODE
    grants: tuple[str, ...] = STAFF_TAG[2:]
    kinds = WHY_TAG
    if any(n["code"] == "counter_no_access" for n in data["needs"]):  # данных нет, даже если код на сайте работает
        return {"status": "staff", "why": "no_access"}
    if done["code"] and done["webmaster"]:
        return None
    if done["code"]:
        codes += STAFF_TAG[:2]
    else:  # счетчик выбран: согласия ждет только Вебмастер
        grants, kinds = () if done["counter"] else COUNTER_GRANTS, WHY
    need = next((n for n in data["needs"] if n["code"] in codes or n["code"] in grants and not asks), None)
    if need is None:
        return None
    why = None if need.get("empty_tag") else kinds.get(need["code"])  # пустой тег это не чужой код
    return {"status": "staff", **({"why": why} if why else {}), **({"tag": True} if done["code"] else {})}


def _code(data, asks: bool = False) -> dict | None:
    """Код для вставки. Только то, чего ждет настройка сайта: второй счетчик рядом с работающим не предлагаем, а
    работающий счетчик без кода подтверждения Вебмастера это еще не «готово»."""
    steps = CODE_STEPS.get(data["channel"])
    if data["status"] == "off":
        return None
    if steps is None:
        return _code_by_us(data, asks)
    if data["status"] == "active" and data["yandex"]:
        code_needs = [n for n in data["needs"] if n["code"] == "install_code"]
        asked = [n.get("reason") for n in code_needs]
        other = any(n["code"] == "webmaster_other_code" for n in data["needs"])  # на главной прежний код, нужен новый
        empty = any(n.get("empty_tag") for n in data["needs"])  # тег без кода: заменить его, а не ставить второй
        values, done = data["values"], data["steps"]
        no_tag = None in asked or other or any(n.get("tag") for n in code_needs)
        tag = values["verification_tag"] if no_tag and not done["webmaster"] else None
        # not_determined: счетчик может стоять в тег-менеджере
        no_access = any(n["code"] == "counter_no_access" for n in data["needs"])  # такой счетчик не раздаем
        counter = values["counter_code"] if asked and not any(asked) and not done["code"] and not no_access else None
        # вставка на сайте уже есть или может быть, но работает ли она, не видно: второй код не даем, просим проверить
        # Метрика не ответила или счетчик заведен для другого адреса: это разбирает сотрудник, клиенту искать нечего
        wait = not done["code"] and any(r in STAFF_REASONS for r in asked)
        known = done["code"] or counter or wait or not any(asked)
        check = None if known else "off" if "inactive" in asked else "unseen"
        extra = {"check": check, "counter_id": values["counter_id"]} if check else {}
        if tag or counter:
            return {**extra, "status": "ready", "text": "\n".join(v for v in (tag, counter) if v), "steps": list(steps),
                    "counter": bool(counter), "replace": other or bool(tag and empty),
                    **({"empty": True} if tag and empty else {})}
        if check:
            return {**extra, "status": "check"}
        if wait:
            return {"status": "wait"}
        if staff := _staff(data, asks):
            return staff
        if not data["needs"] and not done["code"]:
            return {"status": "preparing"}
    return {"status": "done"} if data["steps"]["code"] else None


def _code_by_us(data, asks: bool) -> dict | None:
    """WordPress и репозиторий: код ставим мы, вставлять его клиенту не даем. Показываем только то, из-за чего не
    поставили: вставка на сайте уже есть или может быть (check), проверяем сами (wait), разбирает сотрудник (staff)."""
    if data["status"] != "active" or not data["yandex"]:
        return None
    reasons = [n.get("reason") for n in data["needs"] if n["code"] == "install_code"]
    waits = _staff(data, asks)
    if data["steps"]["code"]:  # счетчик работает: не хватать может только кода подтверждения Яндекса
        reasons = [] if data["steps"]["webmaster"] else [r for r in reasons if r not in (
            *site_setup.COUNTER_REASONS, "metrika_silent")]
        return waits or ({"status": "staff", "tag": True} if reasons else None)
    if any(r in STAFF_REASONS for r in reasons):
        return {"status": "wait"}
    if any(r in site_setup.COUNTER_REASONS for r in reasons):
        return {"status": "check", "check": "off" if "inactive" in reasons else "unseen",
                "counter_id": data["values"]["counter_id"]}
    hidden = data["channel"] == "repo" and any(n["code"] == "code_not_visible" for n in data["needs"])
    return waits or ({"status": "staff"} if reasons or hidden else None)


# что мешает адресу подтвержденного блога и что с этим сделать. Кодов нет здесь: запись клиента верна, чинить нам
DNS_FIX = {
    "a_missing": "Записи, которая ведет на наш сервер, нет. Добавьте ее.",
    "a_wrong": "Запись ведет не на наш сервер. Оставьте для этого имени одно значение, то, что ниже. Домен в "
               "Cloudflare: выключите прокси, облако серое.",
    "cname_present": "Для этого имени есть другая запись CNAME. Замените ее на ту, что ниже.",
    "aaaa_present": "Для этого имени есть лишняя запись AAAA. Удалите ее.",
    "caa_blocks": "Запись CAA домена запрещает нам выпустить сертификат. Разрешите в ней letsencrypt.org.",
    "caa_critical": "В настройках домена есть запись CAA, которую центр сертификации не знает, а она помечена "
                    "обязательной (флаг 128). Из-за нее сертификат для блога не выдадут. Удалите ее или поставьте "
                    "флаг 0.",
}
DNS_RECORD = ("a_missing", "a_wrong", "cname_present")  # в этих случаях нужна и сама запись


def _dns(db, client_id, data) -> dict | None:
    """Запись домена для блога на поддомене: его завел сотрудник в кабинете или «Запросить доступы» (решение 1446).
    Статьи идут на сам сайт: блог местом статей не называем и новых записей для него не просим. Прежний блог, который
    из-за записи не открывается, остается: в нем уже могут быть статьи. При споре места (place_conflict) статьи не
    идут никуда, это не «на сам сайт»."""
    row, site = blog.get(db, client_id), site_setup.site_of(db, client_id)
    if row is None or not row.enabled or site.blog_place == "path" or blog.issues(row, site):
        return None
    target = site_target(db, client_id)  # туда же отправит статьи публикатор
    elsewhere = target["kind"] != "blog" and target["reason"] not in ("no_access", "place_conflict")
    names = {"host": row.host, "name": domain_names.shown_host(row.host)}
    found = blog.view(row, site)
    extra: dict = {}
    if row.verified_at is None:
        if elsewhere:
            return None
        kinds = ["cname"] if found["primary_records"] == "cname" else ["a", "txt"]
        extra = {"overdue": blog.overdue(db, row)}
    else:  # владение подтверждено и второй раз не спрашивается, но без рабочего адреса блог не откроется
        if row.dns_status == "ok":
            return {"status": "done", **names} if target["ready"] and not elsewhere else None
        problems = [p for p in DNS_FIX if p in (row.dns_problems or ())]
        if not problems:
            # резолверы не ответили или чинить нам
            return None if elsewhere else {"status": "wait", **names}
        extra = {"fix": [DNS_FIX[p] for p in problems], "past": elsewhere}
        kinds = ["cname" if row.verify_method == "cname" else "a"] if set(problems) & set(DNS_RECORD) else []
    tail = "." + blog.site_domain(site.url)
    records = [found["records"][k] for k in kinds]
    return {"status": "pending", **names, "checked": row.dns_checked_at is not None, **extra,
            "records": [{**r, "short": r["name"].removesuffix(tail)} for r in records]}


def blog_offer(db: Session, client_id) -> str | None:
    """Имя блога, который «Запросить доступы» заведет вместе со ссылкой, или None. Только Тильда на своем домене,
    пока сами мы в нее не публикуем: другого способа у нее нет. Человек уже отвечал, где выходят статьи, или блог уже
    заводили: выбор за ним. На сайте нашелся блог, имя blog.<домен> занято (и если его подтвердил другой проект)
    или не проверено: тоже не предлагаем."""
    site = site_setup.site_of(db, client_id)
    if site is None or site.blog_place is not None or get_settings().tilda_server:
        return None
    probe = site_check.last(db, client_id)
    domain = blog.site_domain(site.url)
    if (probe is None or probe.get("status") != "ok" or blog.site_domain(probe.get("url") or "") != domain
            or (probe.get("blog") or {}).get("status") != "none" or domain_names.on_platform(domain)
            or site_setup.channel_of(db, client_id, site, probe) != "tilda"
            or blog.get(db, client_id) is not None or repo_access.state(db, client_id) != "none"):
        return None
    try:
        host = blog.normalize_host("blog", site.url)
    except blog.BlogError:
        return None
    return None if blog.verified_elsewhere(db, host, client_id) else host


def begin_blog(db: Session, client: Client, user_id, host: str, allow_counter: bool = False) -> bool:
    """Завести блог, который показали у кнопки: ответ «на поддомене» и сам блог одной записью, как `PUT /api/blog`.
    Без commit. False: предложение уже другое или имя занято, ничего не записано, ссылке это не мешает."""
    site = db.scalar(select(Site).where(Site.client_id == client.id).with_for_update()
                     .execution_options(populate_existing=True))
    if site is None or blog_offer(db, client.id) != host:
        return False
    try:
        with db.begin_nested():
            blog.save(db, client, site, user_id, host=host, description="", metrika_id=None, indexable=True,
                      allow_counter=allow_counter)
            site.blog_place, site.blog_url, site.updated_at = "subdomain", None, blog.now()
    except (blog.BlogError, IntegrityError):
        return False
    return True


def _staff_blog(db: Session, client_id, data) -> dict | None:
    """Блог в карточке сотрудника: offer (заведет кнопка) или состояние записи домена, как на странице клиента.
    fix: домен подтвержден, а запись пропала или с ошибкой.
    Клиента просим исправить ее, а не добавить (решение 1403)."""
    if host := blog_offer(db, client_id):
        return {"status": "offer", "host": host, "name": domain_names.shown_host(host)}
    found = _dns(db, client_id, data)
    return found and {"status": "fix" if found.get("fix") else found["status"], "host": found["host"],
                      "name": found["name"]}


def staff_state(db: Session, client_id, active: bool) -> dict:
    """Строки «WordPress» и «Блог» карточки сотрудника. None: сайт не на WordPress, о блоге сказать нечего."""
    data = site_setup.view(db, client_id)
    if data["site"] is None or data["held"]:
        return {"wordpress": None, "blog": None}
    return {**_staff_wordpress(db, client_id, data, active), "blog": _staff_blog(db, client_id, data)}


def _staff_wordpress(db: Session, client_id, data, active: bool) -> dict:
    if data["channel"] != "wordpress":
        return {"wordpress": None}
    row = wpc.get(db, client_id)
    status = row.status if row is not None else None
    if status == "active":
        return {"wordpress": "connected"}
    if status == "needs_action":
        return {"wordpress": "lost"}
    return {"wordpress": "pending" if active else "missing"}


def _error(code: str, status: int) -> JSONResponse:
    return JSONResponse({"error": code}, status_code=status)


def _open(db: Session, token: str) -> tuple[dict | None, JSONResponse | None]:
    """Действующая ссылка, автор которой все еще ведет проект, или готовый отказ."""
    link = invites.lookup(db, token)
    if link is None or db.scalar(select(Membership.user_id).where(
            Membership.client_id == link["client_id"], Membership.user_id == link["created_by"],
            Membership.role == "owner")) is None:
        return None, _error("invalid_link", 410)
    if service_hold.is_held(db, link["client_id"]):
        return None, _error("service_hold", 409)
    return link, None


@subrouter.post("/wordpress")
def wordpress(body: Folder, db: Session = Depends(get_db), settings: Settings = Depends(get_settings),
              checker: wpc.Checker = Depends(wpc.get_checker)):
    """Адрес страницы плагина с кнопкой «Разрешить». Плагина еще нет: {error: no_plugin}.
    path: WordPress стоит в папке сайта; без него берем папку прежнего доступа (`_install`)."""
    link, refusal = _open(db, body.token)
    if link is None or refusal is not None:
        return refusal
    row = wpc.get(db, link["client_id"])
    if row is not None and row.status == "active":
        return _error("already_connected", 409)
    site = wpc.site_of(db, link["client_id"])
    try:
        url = wpc.wp_url(site.url, body.path or urlsplit(_install(row, site.url)).path)
        address, nonce = begin(db, settings, checker, link["client_id"], url,
                               lambda attempt: wa.link_ref(link["id"], url, attempt), link["id"], plugin_only=True)
    except wpc.InputError as e:
        return _error("bad_path" if body.path else e.code, 422)
    except BeginError as e:
        return _error(e.code, e.status)
    response = JSONResponse({"url": address, "host": urlsplit(address).hostname})
    name = nonce_cookie(wa.LINK_COOKIE, str(link["id"]))
    put_cookie(response, name, nonce, settings, wa.COOKIE_PATH, y.STATE_TTL)
    return response


@subrouter.post("/check")
def check(body: Secret, db: Session = Depends(get_db), resolver=Depends(blog.get_resolver),
          runner=Depends(site_setup.get_runner), deps=Depends(site_setup.get_deps),
          google_deps=Depends(google_site.get_deps)):
    """Человек вставил код или добавил запись: проверить сейчас. Частота та же, что у кнопок кабинета; слишком часто:
    просто отдаем текущее состояние."""
    link, refusal = _open(db, body.token)
    if link is None:
        return refusal
    cid = link["client_id"]
    state, soon = page_state(db, cid, link) or {}, False
    if (state.get("code") or {}).get("status") in ("ready", "check") or (
            state.get("wordpress") or {}).get("status") in (*PLUGIN_NEEDS, "code_not_visible"):
        try:
            if site_setup.check_now(db, cid):
                site_setup.submit(cid, runner, deps)
        except site_setup.Refused as e:
            soon = e.code == "rate_limited"
    if state.get("google") or (state.get("code") or {}).get("google"):
        try:
            google_site.check_now(db, cid, link["created_by"])
            google_site.submit(cid, runner, google_deps)
        except google_site.Refused as e:
            soon = soon or e.code == "rate_limited"
    if (state.get("dns") or {}).get("status") in ("pending", "wait"):
        publish_connection.check_blog(db, cid, link["created_by"], resolver, blog.get(db, cid),
                                      site_setup.site_of(db, cid))
        blog_sweep.asked(db, cid, link["created_by"])  # страница обещает: дальше проверим сами
    db.expire_all()
    return {"site": page_state(db, cid, link), "soon": soon}  # soon: только что проверяли, нового прохода не будет


def callback(request: Request, db: Session, checker: wpc.Checker, resume) -> RedirectResponse:
    """Возврат из WordPress по ссылке (`wp_routes.callback`). Сеанс кабинета этого браузера не читается. Пароль лежит в
    строке запроса: в журнал идет только вид сбоя, в адрес ответа только код. resume(client_id): продолжить настройку
    сайта сразу, не дожидаясь обхода."""
    used: list = []
    try:
        result = _finish(request, db, checker, used, resume)
    except crypto.CryptoError:
        db.rollback()
        result = "storage"
    except Exception as e:  # noqa: BLE001 - в сообщении может быть запрос с паролем
        db.rollback()
        log.error("wordpress по ссылке: сбой %s", type(e).__name__)
        result = "failed"
    response = RedirectResponse("/access-link?site=" + result, status_code=303,
                                headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    if used:
        response.delete_cookie(used[0], path=wa.COOKIE_PATH)
    return response


def _finish(request: Request, db: Session, checker: wpc.Checker, used: list, resume) -> str:
    state = request.query_params.get("state", "")
    invite_id, url, attempt = wa.parse_link_ref(_peek_ref(state))
    name = nonce_cookie(wa.LINK_COOKIE, invite_id)
    try:
        same = y.check_state(y.state_key(), state, request.cookies.get(name, ""), invite_id,
                             svc.DbNonceStore(db)) == wa.link_ref(invite_id, url, attempt)
    except y.OAuthError:
        same = False
    if not same:
        return "state_invalid"
    used.append(name)
    link = invites.lookup_id(db, invite_id)
    if link is None or link["created_by"] is None:
        drop_issued(request, url, checker, invite_id)
        return "invalid_link"
    cid, author = link["client_id"], link["created_by"]

    def valid(db: Session) -> bool:  # ссылку могли отозвать, а работу остановить, пока отвечал сайт
        return invites.confirm(db, link["id"], cid) and not service_hold.is_held(db, cid)

    result = outcome(db, request, cid, author, url, checker, attempt, link_valid=valid)
    if result == "owner_only":  # тот, кто дал ссылку, проект больше не ведет
        result = "invalid_link"
    if result != "ok":
        wpc.audit_authorize(db, cid, author, result)
    else:
        resume(cid)
    return result
