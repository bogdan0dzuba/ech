"""Проба сайта клиента для мастера подключения (Issue #110): лимит частоты, краткий вид результата, хранение.

Сам обход сайта делает echo_api.site_probe (защита от SSRF там). Здесь только то, что нужно кабинету:
движок и номера счетчиков Метрики на главной. Правило честности: нет данных = «нет данных», а не «нет счетчика».
"""
import re
import threading
from collections.abc import Callable
from datetime import datetime

from sqlalchemy import and_, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from echo_api import blog, blog_dns, domain_info, site_diagnostics, site_probe
from echo_api.models import SiteProbe
from echo_api.yandex_api import host_of

PROBE_INTERVAL = 30  # секунд: один запуск на клиента и один на домен (проба делает до ~48 запросов к сайту)
# Окно «проба идет»: верхняя граница пробы (HTTP до site_probe.TOTAL_TIMEOUT 25 с, DNS не больше
# domain_info.DNS_BUDGET 8 с, вместе 33 с) плюс запас. Короче нельзя: после окна claim выдал бы слот второй раз
# и пустил параллельную пробу домена.
RUNNING_WINDOW = 45
LOCK_KEY = 110_001  # первый ключ advisory-блокировки: не пересекается с блокировками других модулей
PROBE_CONCURRENCY = 6  # одновременных проб на процесс: проба держит поток сервера до ~33 секунд (HTTP 25 и DNS до 8)
_slots = threading.BoundedSemaphore(PROBE_CONCURRENCY)
ENGINES = ("wordpress", "tilda", "bitrix", "static", "unknown")
GENERATORS = ("astro", "hugo", "next", "gatsby", "jekyll", "eleventy", "hexo", "docusaurus", "vuepress", "vitepress",
              "nuxt")
MAX_COUNTERS = 5
_DIGITS = re.compile(r"^[0-9]{5,10}$")
_GA4_ID = re.compile(r"^G-[A-Z0-9]{4,20}\Z")

Prober = Callable[[str], dict]


def run_probe(url: str) -> dict:
    """Боевой вызов пробы. В тестах подменяется зависимостью get_prober."""
    # discover: поля domain и blog (Issue #496); клиент DNS берет резолверы из ECHO_DNS_RESOLVERS, как проверка блога
    dns = blog_dns.Resolver(blog.resolvers(), timeout=domain_info.DNS_TIMEOUT)
    return site_probe.probe(url, discover=True, dns_resolver=dns)


def get_prober() -> Prober:
    return run_probe


def try_acquire() -> bool:
    """Общий потолок одновременных проб: иначе медленные сайты займут все потоки сервера (вход и /api/me встанут)."""
    return _slots.acquire(blocking=False)


def release() -> None:
    _slots.release()


def _no_data(url: str, checked_at, reason: str, result: dict | None = None) -> dict:
    """Домен от сайта не зависит (только DNS): при недоступном сайте поле domain остается, если проба его успела."""
    return {"url": url, "checked_at": checked_at, "status": "no_data", "reason": reason[:200], "engine": None,
            "generator": None, "counters": {"status": "no_data", "ids": []}, "ga4": {"status": "no_data", "ids": []},
            "verification": None, "domain": domain_info.clean_view((result or {}).get("domain")),
            "blog": {"status": "no_data", "url": None, "via": None}}


def _view_of(result: dict, url: str) -> dict:
    """Краткий вид результата пробы. engine: wordpress, tilda, bitrix, static, unknown (нет признаков или они спорят)
    или null (нет данных). counters.status: found, not_in_html (в коде главной нет, внешние скрипты не проверялись),
    not_determined (тег-менеджер или страница прочитана не полностью), no_data."""
    checked_at = result.get("checked_at")
    if result.get("status") != "ok":
        # у ответа с ошибкой и у стены от ботов причина лежит во вложенном блоке (metrika), а не наверху
        nested = (result.get("metrika") or {}).get("reason") if isinstance(result.get("metrika"), dict) else None
        found = (result.get("reason"), nested)
        reason = next((r for r in found if isinstance(r, str) and r), "Сайт не удалось проверить")
        view = _no_data(url, checked_at, reason, result)
        return {**view, "no_https": True} if result.get("reason_code") == "no_https" else view
    engine = (result.get("engine") or {}).get("value")
    generator = (result.get("engine") or {}).get("generator")
    counters = result.get("metrika") or {}
    status = counters.get("status")
    every = [i for i in (counters.get("ids") or []) if isinstance(i, str) and _DIGITS.match(i)]
    ids = every[:MAX_COUNTERS]
    if status == "found" and ids:
        counters_view = {"status": "found", "ids": ids}
        inactive = [i for i in (counters.get("inactive") or []) if i in ids]
        if inactive:  # номер в коде есть, а выполняется ли он, неизвестно: это не подтверждение установки
            counters_view["inactive"] = inactive
    elif status in ("not_found_in_html", "not_determined"):
        counters_view = {"status": "not_in_html" if status == "not_found_in_html" else "not_determined", "ids": []}
    else:
        counters_view = {"status": "no_data", "ids": []}
    unsure = counters.get("unsure") if counters.get("unsure") in UNSURE else None
    if unsure is None and len(every) > len(ids):
        unsure = "truncated"
    if counters_view["status"] != "no_data" and unsure:
        counters_view["unsure"] = unsure  # может стоять счетчик, которого не видно: второй сами не ставим
    return {
        "url": url,
        "checked_at": checked_at,
        "status": "ok",
        "reason": None,
        "engine": engine if engine in ENGINES else None,
        # генератор сайта из файлов (astro, hugo, next...): только при engine static, иначе null
        "generator": generator if engine == "static" and generator in GENERATORS else None,
        "counters": counters_view,
        "ga4": _ga4_view(result.get("ga4")),
        "verification": _verification_view(result.get("verification")),
        **({"yandex_tag_empty": True} if result.get("yandex_tag_empty") is True else {}),
        "domain": domain_info.clean_view(result.get("domain")),
        "blog": _blog_view(result.get("blog")),
    }



def view_of(result: dict, url: str) -> dict:
    """Краткий вид и подсказки сохраняют время исходной проверки."""
    view = _view_of(result, url)
    view['diagnostics'] = site_diagnostics.diagnose(result, url)
    return site_diagnostics.with_freshness(view)

def _ga4_view(found) -> dict:
    """Как counters: found, not_in_html, not_determined, no_data (проба старой версии или блок не прочитан)."""
    found = found if isinstance(found, dict) else {}
    ids = [i for i in (found.get("ids") or []) if isinstance(i, str) and _GA4_ID.match(i)][:MAX_COUNTERS]
    status = found.get("status")
    if status == "found" and ids:
        inactive = [i for i in (found.get("inactive") or []) if i in ids]
        return {"status": "found", "ids": ids, **({"inactive": inactive} if inactive else {})}
    if status in ("not_found_in_html", "not_determined"):
        return {"status": "not_in_html" if status == "not_found_in_html" else "not_determined", "ids": []}
    return {"status": "no_data", "ids": []}


def _verification_view(found):
    """Метатеги подтверждения прав на главной: {google, yandex} или None (нет данных)."""
    if not isinstance(found, dict):
        return None
    # True: метатег есть; False: нет; None: нет данных (страница прочитана не полностью)
    return {key: (True if found.get(key) is True else None if found.get(key) is None else False)
            for key in ("google", "yandex")}


UNSURE = ("number", "manager", "truncated")
BLOG_STATUSES = ("found", "subdomain_found", "none", "no_data")
BLOG_VIA = ("link", "sitemap", "wp_json", "subdomain")


def _blog_view(found) -> dict:
    """Блог: {status, url, via}. Нет поля (проба старой версии или обнаружение выключено) или оно битое: no_data.
    Адрес из чужой страницы показываем только http и https, без управляющих символов; по нему сервер не ходит."""
    found = found if isinstance(found, dict) else {}
    status = found.get("status")
    if status not in BLOG_STATUSES:
        return {"status": "no_data", "url": None, "via": None}
    url = found.get("url")
    if status in ("found", "subdomain_found") and isinstance(url, str) and len(url) <= 300 and url.isprintable():
        scheme = url.split(":", 1)[0].lower()
        url = url if scheme in ("http", "https") and "://" in url and "<" not in url and ">" not in url else None
    else:
        url = None
    via = found.get("via") if status in ("found", "subdomain_found") and found.get("via") in BLOG_VIA else None
    return {"status": status, "url": url, "via": via}


class Claim:
    """Итог попытки занять запуск. kind: run (идти на сайт, slot нужен для store), cached (свежий результат
    другого клиента по тому же домену, сайт не трогаем, view готов), limited (рано: лимит частоты или проба
    этого домена идет прямо сейчас)."""

    def __init__(self, kind: str, slot: datetime | None = None, view: dict | None = None):
        self.kind, self.slot, self.view = kind, slot, view


def claim(db: Session, client_id, host: str, url: str, keep: bool = False) -> Claim:
    """Занять запуск: не чаще раза в PROBE_INTERVAL на клиента и на домен (счетчик в базе, работает при нескольких
    процессах и потоках: запросы по одному домену идут через advisory-блокировку до конца транзакции).

    Свежий результат другого клиента по тому же домену (младше интервала) отдается без нового обхода сайта:
    чужие запуски не закрывают клиенту проверку собственного сайта, а сайт не получает лишней нагрузки. Если
    чужая проба этого домена идет прямо сейчас (не дольше RUNNING_WINDOW), ответ limited. Слот занимается до запроса
    к сайту. keep: чужая неудача прежний результат клиента не заменяет (`refresh`)."""
    interval = text("interval '%d seconds'" % PROBE_INTERVAL)
    db.execute(select(func.pg_advisory_xact_lock(LOCK_KEY, func.hashtext(host))))
    others = (SiteProbe.host == host, SiteProbe.client_id != client_id)
    # Отдаем только законченный результат (не строку, где идет проба другого адреса) и со временем исходной пробы:
    # копия не продлевает свежесть, поэтому сайт проверяется заново не реже раза в интервал.
    shared = db.execute(
        select(SiteProbe.result, SiteProbe.result_at)
        .where(
            *others,
            SiteProbe.running.is_(False),
            SiteProbe.result.is_not(None),
            SiteProbe.result_at > func.now() - interval,
        )
        .order_by(SiteProbe.result_at.desc())
        .limit(1)
    ).first()
    window = text("interval '%d seconds'" % RUNNING_WINDOW)
    running = select(SiteProbe.client_id).where(
        *others, SiteProbe.running.is_(True), SiteProbe.probed_at > func.now() - window
    )
    if shared is None and db.scalar(running):
        db.rollback()
        return Claim("limited")
    view = None if shared is None else site_diagnostics.with_freshness(dict(shared.result, url=url))
    values = {"client_id": client_id, "host": host, "probed_at": func.now(), "running": shared is None}
    # прежний result остается до конца пробы
    update_set = {"host": host, "probed_at": func.now(), "running": shared is None}
    if view is not None:
        values |= {"result": view, "result_at": shared.result_at}
        if not keep or view.get("status") == "ok":
            update_set |= {"result": view, "result_at": shared.result_at}
    claimed = db.scalar(
        insert(SiteProbe)
        .values(**values)
        .on_conflict_do_update(
            index_elements=[SiteProbe.client_id],
            set_=update_set,
            # свой слот снова не раньше интервала, а пока проба идет (running), не раньше конца окна RUNNING_WINDOW
            where=and_(
                SiteProbe.probed_at < func.now() - interval,
                or_(SiteProbe.running.is_(False), SiteProbe.probed_at < func.now() - window),
            ),
        )
        .returning(SiteProbe.probed_at)
    )
    db.commit()  # блокировка домена снята
    if claimed is None:
        return Claim("limited")
    return Claim("run", slot=claimed) if view is None else Claim("cached", view=view)


def store(db: Session, client_id, claimed_at: datetime, view: dict | None) -> None:
    """Записать результат, только если слот все еще наш (позже занявший слот не затирается). Интервал лимита
    считается от конца пробы, а не от ее начала. view None: проба не удалась, прежний результат остается."""
    result = {} if view is None else {"result": view, "result_at": func.now()}
    db.execute(
        update(SiteProbe)
        .where(SiteProbe.client_id == client_id, SiteProbe.probed_at == claimed_at)
        .values(probed_at=func.now(), running=False, **result)
    )
    db.commit()


def refresh(db: Session, client_id, host: str, url: str, prober: Prober) -> str:
    """Проверить сайт сейчас в общих пределах. Занято, рано или сайт не ответил: остается то, что было, без ошибки
    (найденные раньше коды доказывают связь аккаунта с сайтом, чужая неудача их не стирает).
    Возвращает busy (общий потолок проб), limited (рано или проба идет), cached или run."""
    if not try_acquire():
        return "busy"
    try:
        before = last(db, client_id)
        db.rollback()
        keep = before is not None and before.get("status") == "ok" and host_of(before.get("url")) == host_of(url)
        slot = claim(db, client_id, host, url, keep)
        if slot.kind != "run" or slot.slot is None:
            return slot.kind
        try:
            view = view_of(prober(url), url)
        except Exception:  # noqa: BLE001 - проба не роняет вызвавшего: нет данных
            view = view_of({"status": "unavailable", "reason": "Внутренняя ошибка пробы"}, url)
        store(db, client_id, slot.slot, None if keep and view["status"] != "ok" else view)
        return "run"
    finally:
        release()


def running(db: Session, host: str) -> bool:
    """Проба этого домена идет прямо сейчас, у любого клиента."""
    found = db.scalar(select(SiteProbe.client_id).where(
        SiteProbe.host == host, SiteProbe.running.is_(True),
        SiteProbe.probed_at > func.now() - text("interval '%d seconds'" % RUNNING_WINDOW)).limit(1))
    db.rollback()
    return found is not None


def last(db: Session, client_id) -> dict | None:
    row = db.scalar(select(SiteProbe).where(SiteProbe.client_id == client_id))
    return None if row is None or row.result is None else site_diagnostics.with_freshness(row.result)

