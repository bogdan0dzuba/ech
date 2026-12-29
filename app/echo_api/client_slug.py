"""Читаемый slug клиента: автоматически из адреса сайта (решение 825) и переименование суперадмином, пока к slug
ничего не привязано (Issue #457).

Новый клиент получает случайный slug `c-xxxxxxxx` (auth_service._new_slug). Как только у клиента есть сайт, slug
заменяется читаемым из адреса сайта (`auto_assign`: сохранение сайта, создание проекта с сайтом, выгрузки входа набора
тем и генерации) по тем же правилам и блокировкам, что ручное переименование. По slug привязаны каталог содержимого
`content/<slug>/` в репозитории статей, импорт, выгрузка блога и путь файла облачного брифа. Поэтому переименовать
можно только клиента, у которого еще нет статей, блога на поддомене и выгрузок облачного брифа (случай «Лида до
первой статьи»). Смена после первой статьи это отдельная задача с переносом папок и переадресацией. Формат и
зарезервированные имена здесь, права и журнал в маршруте.
"""
import hashlib
import re
import unicodedata
import uuid
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import domain_moves, hidden_projects
from echo_api.brief import PUBLIC_REPO_CLIENTS
from echo_api.models import Article, BriefExport, Client, ClientBlog, PlatformAuditLog, Site

SLUG_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{1,30})[a-z0-9]")  # 3-32 знака; проверять только fullmatch
RANDOM_RE = re.compile(r"c-[0-9a-f]{8}")  # форма случайных slug: вручную такое имя не занять
STUB_RE = re.compile(r"deleted-.*")  # префикс заглушки удаленного клиента (client_delete.STUB_PREFIX): не занять
RELEASED = "client.slug_released"  # журнал: имя удаленного клиента (только sha256), не выдается другому (решение 825)
RESERVED = frozenset({"admin", "api", "app", "www", "echo", "content", "clients"})


class SlugError(Exception):
    def __init__(self, code: str, status: int = 400):
        super().__init__(code)
        self.code, self.status = code, status


def check_format(slug: str) -> None:
    """Формат нового slug. Вызывается до обращения к базе. fullmatch, а не match: `$` пропустил бы перевод строки."""
    if not isinstance(slug, str) or SLUG_RE.fullmatch(slug) is None:
        raise SlugError("invalid_slug")
    # публичные клиенты (их папка лежит в открытом репозитории ech): имя другого клиента увело бы туда его бриф и статьи
    if slug in RESERVED or slug in PUBLIC_REPO_CLIENTS:
        raise SlugError("slug_reserved", 409)
    if RANDOM_RE.fullmatch(slug) or STUB_RE.fullmatch(slug):
        raise SlugError("slug_reserved", 409)


def blocker(db: Session, client: Client) -> str | None:
    """Код причины, по которой slug клиента менять нельзя, или None. Порядок проверок задает код ответа."""
    if client.slug in PUBLIC_REPO_CLIENTS:
        # папка клиента лежит в публичном репозитории ech (решение 83): правило любого такого клиента, а не «нашего»;
        # уходит вместе с переносом его содержимого в ech-content (решение 99, Issue #440)
        return "slug_public_repo"
    # Подготовка выдачи сверяет первоначальные slug и имя карточки. Ручная смена slug между подготовкой и
    # выдачей сделала бы карточку недоступной для активации. В выдаче событие activate записывается и
    # сбрасывается в БД до автоматического имени, поэтому открытой подготовки к тому моменту уже нет.
    if db.scalar(domain_moves.open_preparations().where(
            PlatformAuditLog.object_id == str(client.id)).limit(1)) is not None:
        return "slug_domain_move_pending"
    if db.scalar(select(Article.id).where(Article.client_id == client.id).limit(1)) is not None:
        return "slug_has_articles"
    if db.scalar(select(ClientBlog.id).where(ClientBlog.client_id == client.id).limit(1)) is not None:
        return "slug_has_blog"
    # путь файла выгрузки брифа содержит slug: смена не переносит файл у получателя
    if db.scalar(select(BriefExport.id).where(BriefExport.client_ref == str(client.id)).limit(1)) is not None:
        return "slug_has_brief_export"
    return None


def released_sha(slug: str) -> str:
    return hashlib.sha256(slug.encode("utf-8")).hexdigest()


def _was_used_by_other(db: Session, client_id, slug: str) -> bool:
    """Имя раньше носил другой клиент: журнал `client.slug` (поле old или new: имя, полученное и потом смененное) или
    имя удаленного клиента (`client.slug_released`, только sha256 имени, пишет исполнение удаления; решение 825). Его
    файлы могли остаться в `content/<имя>/`: новый владелец имени получил бы их публикацию. Свое прежнее имя вернуть
    можно."""
    rows = db.scalars(select(PlatformAuditLog.object_id).where(
        PlatformAuditLog.action == "client.slug",
        (PlatformAuditLog.detail["old"].as_string() == slug) | (PlatformAuditLog.detail["new"].as_string() == slug)))
    if any(r != str(client_id) for r in rows):
        return True
    return db.scalar(select(PlatformAuditLog.id).where(
        PlatformAuditLog.action == RELEASED,
        PlatformAuditLog.detail["sha"].as_string() == released_sha(slug)).limit(1)) is not None


def blocked_ids(db: Session, ids: list) -> dict:
    """Для списка клиентов возвращает {id: код причины} по правилам blocker без запроса на каждого клиента."""
    out: dict = {}
    if not ids:
        return out
    pending = domain_moves.open_preparations().with_only_columns(PlatformAuditLog.object_id)
    for target in db.scalars(pending.where(PlatformAuditLog.object_id.in_([str(cid) for cid in ids]))):
        out[uuid.UUID(target)] = "slug_domain_move_pending"
    for code, query in (
        ("slug_has_articles", select(Article.client_id).where(Article.client_id.in_(ids))),
        ("slug_has_blog", select(ClientBlog.client_id).where(ClientBlog.client_id.in_(ids))),
        ("slug_has_brief_export", select(BriefExport.client_id).where(BriefExport.client_id.in_(ids))),
    ):
        for cid in set(db.scalars(query)):
            out.setdefault(cid, code)
    return out


def rename(db: Session, client_id, new_slug: str) -> tuple[str, str]:
    """Сменить slug. Возвращает (старый, новый). Строка клиента блокируется до проверки привязок: параллельная вставка
    статьи берет блокировку на эту строку (внешний ключ), поэтому после ожидания проверка уже видит ее. Коммит делает
    вызывающий (вместе с журналом)."""
    check_format(new_slug)
    # populate_existing: после ожидания блокировки объект в сессии мог устареть (второе переименование того же клиента)
    client = db.scalar(select(Client).where(Client.id == client_id).with_for_update()
                       .execution_options(populate_existing=True))
    if client is None:
        raise SlugError("not_found", 404)
    if client.slug == new_slug:
        raise SlugError("slug_unchanged", 409)
    code = blocker(db, client)
    if code is not None:
        raise SlugError(code, 409)
    if db.scalar(select(Client.id).where(Client.slug == new_slug)) is not None:
        raise SlugError("slug_taken", 409)
    if _was_used_by_other(db, client.id, new_slug):
        raise SlugError("slug_was_used", 409)
    old, client.slug = client.slug, new_slug
    db.flush()  # уникальный индекс: гонку двух переименований ловит маршрут (IntegrityError, ответ slug_taken)
    return old, new_slug


# ---- slug из адреса сайта (решение 825) ---------------------------------------------------------------------------

# вторые уровни, которые сами по себе не имя (shop.co.uk -> shop, firma.msk.ru -> firma)
_SECOND_LEVEL = frozenset({"co", "com", "net", "org", "gov", "edu", "ac", "biz", "info", "pp", "msk", "spb"})
_TRANSLIT = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
                     ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p", "r", "s",
                      "t", "u", "f", "h", "ts", "ch", "sh", "sch", "", "y", "", "e", "yu", "ya"]))
# украинские и белорусские буквы и латинские без разложения на букву и знак; ü, é, ç и им подобные теряют знак в _label
_TRANSLIT |= {"і": "i", "ї": "yi", "є": "ye", "ґ": "g", "ў": "u", "ß": "ss", "ø": "o", "æ": "ae", "œ": "oe", "ł": "l",
              "đ": "d", "ð": "d", "þ": "th", "ı": "i"}
BASE_MAX = 28  # место под суффикс -NN в пределе 32 знаков
SUFFIX_MAX = 20  # base, base-2 ... base-20


def _label(label: str) -> str:
    if label.startswith("xn--"):
        try:
            label = label.encode("ascii").decode("idna")
        except UnicodeError:
            return ""
    label = unicodedata.normalize("NFKC", label).lower()
    return "".join(_TRANSLIT[ch] if ch in _TRANSLIT else _bare(ch) for ch in label)


def _bare(ch: str) -> str:
    """Буква без надстрочных и подстрочных знаков: ü -> u, ќ -> к -> k. Только для букв вне таблицы: й и ё в ней сами
    по себе, а не и и е."""
    return "".join(_TRANSLIT.get(c, c) for c in unicodedata.normalize("NFKD", ch) if not unicodedata.combining(c))


def base_from_url(url: str | None) -> str | None:
    """Основа slug из адреса сайта: имя хоста без www и зоны, метки через дефис, кириллица латиницей. Адрес без имени
    (IP, пусто, нет латиницы и цифр): None, slug остается случайным."""
    try:
        host = (urlsplit(url or "").hostname or "").rstrip(".")
    except ValueError:
        return None
    if not host or ":" in host or re.fullmatch(r"[0-9.]+", host):
        return None
    labels = host.split(".")
    if labels[0] == "www":
        labels = labels[1:]
    if len(labels) >= 2:
        labels = labels[:-1]  # зона
    if len(labels) >= 2 and labels[-1] in _SECOND_LEVEL:
        labels = labels[:-1]
    name = re.sub(r"[^a-z0-9]+", "-", "-".join(_label(x) for x in labels)).strip("-")
    name = name[:BASE_MAX].strip("-")
    if not name:
        return None
    if len(name) < 3:
        name += "-site"
    return name


def candidates(base: str):
    yield base
    for n in range(2, SUFFIX_MAX + 1):
        yield f"{base}-{n}"


def _free(db: Session, client_id, slug: str) -> bool:
    try:
        check_format(slug)
    except SlugError:
        return False
    if db.scalar(select(Client.id).where(Client.slug == slug), execution_options=hidden_projects.SEE) is not None:
        return False
    return not _was_used_by_other(db, client_id, slug)


def auto_candidate(db: Session, client: Client) -> str | None:
    """Какой slug получит клиент автоматически (только чтение, для просмотра в админке). None: slug уже читаемый,
    к нему что-то привязано, у клиента нет сайта или из адреса не выходит имени."""
    if not RANDOM_RE.fullmatch(client.slug) or blocker(db, client) is not None:
        return None
    url = db.scalar(select(Site.url).where(Site.client_id == client.id))
    base = base_from_url(url)
    if base is None:
        return None
    return next((c for c in candidates(base) if _free(db, client.id, c)), None)


def needs_manual(db: Session, client: Client) -> bool:
    """Случайный slug, свободный от привязок, которому имя из адреса сайта не назначить (адрес без имени, все варианты
    заняты): выгрузка отказывает `slug_random`, ручное переименование возможно. Случайный slug с привязками (статья,
    блог, выгрузка брифа) не «нужно переименовать»: папка уже под ним и больше не меняется, выгрузки идут под ним."""
    return (RANDOM_RE.fullmatch(client.slug) is not None and blocker(db, client) is None
            and auto_candidate(db, client) is None)


def auto_assign(db: Session, client_id, url: str | None = None, taken=frozenset()) -> str | None:
    """Заменить случайный slug читаемым из адреса сайта (решение 825). Только пока slug случайный и к нему ничего не
    привязано (те же правила `blocker`, `check_format`, занятость и журнал прежних имен, что у ручного переименования);
    ни одно имя не подошло: slug остается случайным, отказа нет. Пишет журнал платформы (`client.slug`, source auto:
    по нему `_was_used_by_other` не отдаст имя другому клиенту); журнал клиента не пишется (это не его действие).
    `taken`: имена, занятые вне базы (папки, которые уже лежат в ech-content; знает только канал входа).
    Возвращает новый slug или None. Коммит делает вызывающий; сбой внутри не портит его транзакцию (точка
    сохранения)."""
    # читаемый slug: без блокировки строки клиента (сохранение сайта не ждет чужих вставок со ссылкой на клиента)
    current = db.scalar(select(Client.slug).where(Client.id == client_id))
    if current is None or not RANDOM_RE.fullmatch(current):
        return None
    client = db.scalar(select(Client).where(Client.id == client_id).with_for_update()
                       .execution_options(populate_existing=True))
    if client is None or not RANDOM_RE.fullmatch(client.slug) or blocker(db, client) is not None:
        return None
    return _name_from_site(db, client, url, taken)


def move_from_folder(db: Session, client_id, taken) -> str | None:
    """Имя назначено раньше выдачи (сохранение сайта, создание проекта), а папка с ним в ech-content чужая (#1893):
    дать следующее свободное. Только если нынешнее имя назначил сервер и к нему ничего не привязано: имя, выбранное
    человеком, без него не меняется. Привязки (`blocker`) сверяет rename. Правила, журнал и
    коммит те же, что у auto_assign."""
    client = db.scalar(select(Client).where(Client.id == client_id).with_for_update()
                       .execution_options(populate_existing=True))
    if client is None:
        return None
    last = db.scalar(select(PlatformAuditLog.detail).where(
        PlatformAuditLog.action == "client.slug", PlatformAuditLog.object_id == str(client.id))
        .order_by(PlatformAuditLog.id.desc()).limit(1)) or {}
    if last.get("source") != "auto" or last.get("new") != client.slug:
        return None
    return _name_from_site(db, client, None, taken)


def _name_from_site(db: Session, client: Client, url: str | None, taken) -> str | None:
    """Первое свободное имя из адреса сайта; строку клиента уже заблокировал и проверил вызывающий."""
    if url is None:
        url = db.scalar(select(Site.url).where(Site.client_id == client.id))
    base = base_from_url(url)
    if base is None:
        return None
    for slug in candidates(base):
        if slug in taken or not _free(db, client.id, slug):
            continue
        try:
            with db.begin_nested():
                old, new = rename(db, client.id, slug)
        except (SlugError, IntegrityError):  # гонка за имя с другим клиентом: следующее
            continue
        db.add(PlatformAuditLog(actor_user_id=None, actor_role="system", action="client.slug",
                                object_id=str(client.id), detail={"old": old, "new": new, "source": "auto"}))
        return new
    return None
