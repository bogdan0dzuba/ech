"""Карта сайта клиента для Яндекс Вебмастера (Issue #36, решение 117): чтение, решение «отправлять ли», состояние.

Чтение: обычный публичный GET сайта клиента через site_probe.Fetcher (только публичные адреса, только имя сайта
Вебмастера клиента, редиректы на чужие имена запрещены, лимиты размера и времени). Сначала `Sitemap:` из robots.txt
(тот же сайт), затем /sitemap.xml; индекс карт читается, если в нем не больше MAX_CHILDREN вложенных карт (больше:
unreadable, а не срез). XML-парсера нет (как в audit_crawl): линейный разбор тегов loc. Сжатая (gzip), обрезанная
по размеру и пустая карта не читаются как данные.

Что «карта изменилась»: хеш отсортированного списка адресов (не тела: дата изменения и порядок не важны). Решение об
отправке (decide): только если карту еще не отправляли, она изменилась или прошлая отправка кончилась ошибкой или
неизвестным исходом, и прошло не меньше суток с прошлой попытки на клиента; по таймеру без причины не отправляется.
Карту, которая уже есть в списках Вебмастера (хоть и с новым составом адресов), сборщик не отправляет: итог known.
Попытка занимается условным UPDATE до вызова Яндекса (claim), поэтому «не чаще раза в сутки» держит база, а не
память процесса. Состояние в таблице wm_sync (по клиенту); токенов и ответов Яндекса там нет.
"""
import hashlib
import html
import urllib.parse
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from sqlalchemy import func, or_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from echo_api import site_probe
from echo_api.audit_crawl import iter_locs
from echo_api.models import Connection, WmSync, now
from echo_api.site_probe import ProbeError

# одна попытка отправки на клиента не чаще раза в 22 часа (решение 124): суточный запуск идет с разбросом
# RandomizedDelaySec 15 минут, и предел в 24 часа переносил бы отправку на следующие сутки, если запуск пришел раньше
SUBMIT_INTERVAL = timedelta(hours=22)
MAX_CHILDREN = 10  # вложенных карт индекса за чтение
MAX_URLS = 50_000  # адресов за чтение (предел карты по протоколу)
MAX_SITEMAP_CANDIDATES = 3  # адресов карт из robots.txt
MAX_SITEMAP_URL = 500  # длина адреса карты: столбец wm_sync.sitemap_url и предел тела запроса Яндексу
READ_FAILS = ("not_found", "empty", "unreadable", "site_unreachable", "timeout")


PERMIT = frozenset({"webmaster:hostinfo", "webmaster:verify"})  # права на отправку Sitemap (реестр, раздел 11)


def may_send(conn: Connection) -> bool:
    """Можно ли отправить карту сайта в Вебмастер этого подключения. Право `webmaster:verify` дал Яндексу владелец
    аккаунта, отдельно ни о чем не спрашиваем. Нельзя, если доступ дан по ссылке с кнопкой «Только чтение, ничего не
    добавлять» (`write_consent_at` пусто): это прямой отказ клиента."""
    agreed = conn.delegated_domain is None or conn.write_consent_at is not None
    return agreed and PERMIT <= set(conn.scopes.split())


class SitemapError(Exception):
    """Карту прочитать не удалось. code из READ_FAILS."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Sitemap:
    url: str  # адрес карты, которую отправляем (корневая: индекс или список адресов)
    count: int  # сколько разных адресов страниц в ней
    digest: str  # sha256 отсортированного списка адресов
    urls: tuple = field(default=(), compare=False, repr=False)  # сами адреса: их берет page_watch
    # есть ли в robots.txt строка Sitemap с этим адресом; None: robots.txt не прочитали, «нет» мы не знаем
    in_robots: bool | None = field(default=None, compare=False)


def default_fetch(host: str):
    """fetch(url, limit) -> Response для одного сайта. Новый Fetcher на каждый запрос: общий срок Fetcher рассчитан на
    один запрос, а карта и ее вложения читаются несколькими."""

    def fetch(url, limit):
        return site_probe.Fetcher(allowed_hosts=frozenset({host})).get(url, limit)

    return fetch


def _budgeted(fetch, budget):
    def run(url, limit):
        budget.check()
        return fetch(url, limit)

    return run


def _same_host(url: str, host: str) -> bool:
    try:
        return site_probe.parse_url(url)[1] == host
    except ProbeError:
        return False


def declared(origin: str, robots: str) -> list[str]:
    """Адреса карт из robots.txt. Строка, которая не адрес («https://[x/»), пропускается."""
    out = []
    for value in site_probe.parse_robots(robots)["sitemaps"]:
        try:
            out.append(urllib.parse.urljoin(origin + "/", value))
        except ValueError:
            continue
    return out


def _is_sitemap_xml(text: str) -> str | None:
    lowered = text[:200_000].lower()
    if "<sitemapindex" in lowered or ":sitemapindex" in lowered:
        return "index"
    if "<urlset" in lowered or ":urlset" in lowered:
        return "urlset"
    return None


def _locs(text: str) -> list[str]:
    out, raw = [], 0
    for value in iter_locs(text, MAX_URLS + 1):  # на один больше предела: так видно, что карта не поместилась
        raw += 1
        if raw > MAX_URLS:  # по числу тегов, до отбора и слияния повторов: часть карты не прочитана
            raise SitemapError("unreadable")
        value = html.unescape(value).strip()
        if value.lower().startswith(("http://", "https://")):
            out.append(value)
    return out


def read(origin: str, fetch=None, budget=None) -> Sitemap:
    """Прочитать карту сайта клиента. origin: https://имя (из идентификатора сайта Вебмастера, не из ввода клиента).
    budget: collect_budget.Budget; перед каждым чтением (robots.txt, карта, вложенная карта) проверяется, вышедшее
    время поднимает ClientTimeout, новое чтение не начинается (Issue #523: индекс из 10 вложенных карт на трех адресах
    это до 45 чтений по 25 с). Бросает SitemapError."""
    try:
        host = site_probe.parse_url(origin)[1]
    except ProbeError:
        raise SitemapError("site_unreachable") from None
    fetch = fetch or default_fetch(host)
    if budget is not None:
        fetch = _budgeted(fetch, budget)
    candidates: list[str] = []
    lines: list[str] | None = None  # адреса из robots.txt; None: не прочитали
    try:
        robots = fetch(origin + "/robots.txt", site_probe.LIMIT_ROBOTS)
        kind = (robots.header("content-type") or [""])[0].lower()
        if robots.status == 200 and "html" not in kind:
            listed = declared(origin, robots.text)
            lines = None if robots.truncated else listed
            for address in listed[:MAX_SITEMAP_CANDIDATES]:
                if _same_host(address, host) and address not in candidates:
                    candidates.append(address)
        elif robots.status in (404, 410):
            lines = []
    except ProbeError:
        pass  # robots.txt не открылся: остается /sitemap.xml, сбой сайта увидим на нем
    fallback = origin + "/sitemap.xml"
    if fallback not in candidates:
        candidates.append(fallback)
    unreachable = unreadable = False
    empty = False
    for address in candidates:
        if len(address) > MAX_SITEMAP_URL:  # не поместится в wm_sync.sitemap_url и в тело запроса Яндексу
            unreadable = True
            continue
        try:
            found = _read_one(fetch, address, host)
        except ProbeError:
            unreachable = True
            continue
        except SitemapError as e:
            if e.code == "unreadable":
                unreadable = True
            elif e.code == "empty":
                empty = True  # пустая карта не мешает прочитать следующую (устаревшая в robots.txt, живая рядом)
            continue
        if found is not None:
            return replace(found, in_robots=None if lines is None else found.url in lines)
    for code, flag in (("unreadable", unreadable), ("empty", empty), ("site_unreachable", unreachable)):
        if flag:
            raise SitemapError(code)
    raise SitemapError("not_found")


def _read_one(fetch, address: str, host: str) -> Sitemap | None:
    """None: по этому адресу карты нет (404, 410, не карта). ProbeError: сайт не ответил."""
    response = fetch(address, site_probe.LIMIT_SITEMAP)
    if response.status in (404, 410):
        return None
    if response.status >= 500:
        raise ProbeError("site_error", "сайт ответил ошибкой")
    if response.status in (401, 403, 429):
        raise SitemapError("unreadable")  # защита сайта не пустила нас: «карты нет» мы не знаем
    if response.status != 200:
        return None
    if response.body[:2] == b"\x1f\x8b" or response.truncated:
        raise SitemapError("unreadable")  # сжатая или не поместилась в предел: по куску хеш не считаем
    text = response.text
    kind = _is_sitemap_xml(text)
    if kind is None:
        return None
    urls: set[str] = set()
    if kind == "urlset":
        urls.update(_locs(text))
        if len(urls) > MAX_URLS:
            raise SitemapError("unreadable")  # больше предела протокола: по куску хеш не считаем
    else:
        children = [c for c in _locs(text) if _same_host(c, host)]
        if len(children) > MAX_CHILDREN:
            raise SitemapError("unreadable")  # часть вложенных карт не читаем: хеш по остальным был бы ложным
        for child in children:
            part = fetch(child, site_probe.LIMIT_SITEMAP)
            if part.status != 200 or part.body[:2] == b"\x1f\x8b" or part.truncated:
                raise SitemapError("unreadable")  # часть карты не прочитана: хеш по остальному был бы ложным
            if _is_sitemap_xml(part.text) != "urlset":
                raise SitemapError("unreadable")
            urls.update(_locs(part.text))
            if len(urls) > MAX_URLS:
                raise SitemapError("unreadable")  # больше предела протокола: по куску хеш не считаем
    if not urls:
        raise SitemapError("empty")
    digest = hashlib.sha256("\n".join(sorted(urls)).encode()).hexdigest()
    return Sitemap(url=address, count=len(urls), digest=digest, urls=tuple(sorted(urls)))


# ---------------------------------------------------------------- состояние и решение

def map_key(host_id: str, url: str) -> str:
    """Метка «этот сайт и эта карта» для журнала отправок: попытки по другим в счет подряд не идут."""
    return hashlib.sha256(("%s %s" % (host_id, url)).encode()).hexdigest()[:12]


def ensure(db: Session, client_id, host_id: str) -> WmSync:
    """Строка состояния клиента. Сайт Вебмастера сменился: прежнее чтение и отправка к новому не относятся
    (пауза после 429 и суточный предел записи остаются: они про клиента и его токен, иначе переключением сайта
    предел обходился бы). Фиксирует сессию."""
    db.execute(insert(WmSync).values(client_id=client_id, host_id=host_id, updated_at=now()).on_conflict_do_nothing())
    row = db.get(WmSync, client_id, populate_existing=True)
    if row.host_id != host_id:
        reset(row)
        row.host_id = host_id
    db.commit()
    return row


def reset(row: WmSync) -> None:
    row.sitemap_url = row.sitemap_hash = row.sitemap_urls = row.read_status = row.read_at = None
    row.submit_status = row.submit_hash = row.submitted_at = None  # attempted_at остается: сутки на клиента
    row.updated_at = now()


def note_read(db: Session, row: WmSync, found: Sitemap, at: datetime) -> None:
    """Карта прочитана. Другой адрес карты: это другая карта, прежняя отправка к ней не относится. Суточный предел
    (attempted_at) остается: адрес карты может «мигать» от сбоя robots.txt, запись в Вебмастер клиента не чаще раза
    в сутки на клиента при любом адресе."""
    if row.sitemap_url != found.url:
        row.submit_status = row.submit_hash = row.submitted_at = None
    row.sitemap_url, row.sitemap_hash, row.sitemap_urls = found.url, found.digest, found.count
    row.read_status, row.read_at, row.updated_at = "ok", at, now()
    db.commit()


def note_read_failed(db: Session, row: WmSync, code: str) -> None:
    """Карту не прочитали: прежние адрес, хеш и дата удачного чтения остаются (дата данных, не попытки)."""
    row.read_status = code if code in READ_FAILS else "unreadable"
    row.updated_at = now()
    db.commit()


def decide(row: WmSync, found: Sitemap, at: datetime) -> tuple[str, str]:
    """('submit' | 'skip', причина). Причины отправки: first (еще не отправляли), changed (карта изменилась), retry
    (прошлая попытка кончилась ошибкой или неизвестно чем). Причины пропуска: unchanged, rate_limit_wait,
    daily_limit."""
    if row.retry_after_at is not None and at < row.retry_after_at:
        return "skip", "rate_limit_wait"
    if row.submit_hash == found.digest and row.submit_status in ("ok", "known", "permission_missing"):
        return "skip", "unchanged"  # permission_missing при том же хеше: карту Яндекс уже принял, право потом отозвали
    if row.submit_status not in (None, "ok", "known", "permission_missing"):
        why = "retry"
    elif row.submit_hash is None:
        why = "first"
    else:
        why = "changed"
    if row.attempted_at is not None and at - row.attempted_at < SUBMIT_INTERVAL:
        return "skip", "daily_limit"
    return "submit", why


def mark_permission_missing(db: Session, row: WmSync) -> None:
    """Права на запись нет: не пытались, отправка не считается попыткой (суточный предел не тратится)."""
    row.submit_status = "permission_missing"
    row.updated_at = now()
    db.commit()


def claim(db: Session, client_id, at: datetime) -> bool:
    """Занять попытку отправки до вызова Яндекса: условный UPDATE по базе, а не по объекту в памяти. Исход пока
    неизвестен (unknown): если процесс упадет после вызова, следующая попытка пойдет как retry, но не раньше суток."""
    result = db.execute(
        update(WmSync)
        .where(WmSync.client_id == client_id,
               or_(WmSync.attempted_at.is_(None), WmSync.attempted_at <= at - SUBMIT_INTERVAL))
        .values(attempted_at=at, submit_status="unknown", updated_at=now())
    )
    db.commit()
    return result.rowcount == 1


def finish(db: Session, client_id, status: str, digest: str | None = None, at: datetime | None = None) -> None:
    """Итог попытки: ok (digest принят Яндексом), known (Вебмастер уже знает эту карту, отправлять не нужно) или код
    сбоя. У known дата прежней отправки, если она была, остается. known пишется и без claim: это не попытка."""
    values = {"submit_status": status, "updated_at": now()}
    if status in ("ok", "known"):
        values.update(submit_hash=digest)
    if status == "ok":
        values.update(submitted_at=at or now())
    db.execute(update(WmSync).where(WmSync.client_id == client_id).values(**values))


def hold(db: Session, client_id, seconds: int, at: datetime) -> None:
    """Яндекс ответил 429: до этого времени к нему по клиенту не обращаемся. Более поздний прежний срок остается:
    кнопка кабинета идет к Яндексу и во время паузы, ее короткий срок не должен паузу сокращать."""
    until = at + timedelta(seconds=max(1, seconds))
    db.execute(update(WmSync).where(WmSync.client_id == client_id)
               .values(retry_after_at=func.greatest(WmSync.retry_after_at, until), updated_at=now()))
    db.commit()
