"""Бриф клиента: список полей, проверка и слияние по частям.

Поля совпадают с BRIEF_FIELDS в web/src/api/types.ts и таблицей docs/ARCHITECTURE.md («Бриф клиента»).
Контакты это персональные данные (152-ФЗ): только на сервере в России, в облачный бриф не уходят никогда.
"""
import hashlib
import re
from functools import lru_cache
from itertools import combinations
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import labels, pii, service_hold
from echo_api.models import Brief, BriefExport, Client, DeletionRequest, Site, now

FIELDS = (
    "company",
    "services",
    "price_note",
    "experience",
    "sources",
    "topic",
    "audience",
    "regions",
    "competitors",
    "tone",
    "banned_words",
    "facts",
    "goal",
    "channels",
    "contact_name",
    "contact_phone",
    "contact_email",
)
# Класс каждого поля (решение 87, Issue #371, замечание A-DATA-01 аудита): решение «выгружать» записано явно, а не
# получается вычитанием. EXPORT: входит в облачный бриф (передача за пределы России, файл brief-public.md); PII:
# персональные данные, только сервер в России, не уходят никогда; SERVER: только сервер (служебное или спорное поле до
# решения владельца). Новое поле без класса роняет импорт модуля и тесты (check_schema), поле без класса EXPORT в
# выгрузку не попадает. Перевести поле в EXPORT значит сменить схему выгрузки: EXPORT_SCHEMA_VERSION и запись в
# docs/DECISIONS.md; состав полей подтверждает владелец.
EXPORT, PII, SERVER = "export", "pii", "server"
FIELD_CLASS = {
    "company": EXPORT,
    "services": EXPORT,
    "price_note": EXPORT,
    "experience": EXPORT,
    "sources": EXPORT,
    "topic": EXPORT,
    "audience": EXPORT,
    "regions": EXPORT,
    "competitors": EXPORT,
    "tone": EXPORT,
    "banned_words": EXPORT,
    "facts": EXPORT,
    "goal": EXPORT,
    "channels": EXPORT,
    "contact_name": PII,
    "contact_phone": PII,
    "contact_email": PII,
}
PII_FIELDS = frozenset(k for k, c in FIELD_CLASS.items() if c == PII)
# Разрешающий перечень облачного брифа (Issue #16, #371): только поля с классом EXPORT. Автопроверка свободного текста
# на ПДн и просмотр владельцем остаются обязательными.
CLOUD_FIELDS = frozenset(k for k, c in FIELD_CLASS.items() if c == EXPORT)
# Пределы в знаках (кодовых точках). Те же числа в `limit` у полей web/src/brief-fields.ts: их сверяет тест
# test_limits_match_web_contract. «Чем занимается компания» это описание в несколько абзацев, а не название
# (по сообщению владельца 17.12 предел 200 не давал сохранить обычный текст), поэтому у company 5000.
LIMITS = {"company": 5000, "contact_name": 200, "contact_phone": 50, "contact_email": 200, "price_note": 2000,
          "topic": 1000, "channels": 60}
DEFAULT_LIMIT = 5000
MAX_TOTAL = 40000
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


# Каналы публикации (Issue #327, решение 106): коды те же, что в scripts/check_articles.py (CHANNEL_LIMITS), порядок
# канонический. `site` есть всегда и в поле не хранится. Значение поля это не свободный текст, а подмножество этого
# списка: из него сервер сам собирает строку `channels:` облачного брифа, поэтому клиент ее подменить не может.
CHANNELS = ("tg", "max", "vk", "ok", "dzen")


OWN_FACTS = ("experience", "facts")  # сведения, из которых статья ценнее чужих (docs/CONTENT-QUALITY.md, раздел 3)


def has_own_facts(data: dict | None) -> bool:
    return any(str((data or {}).get(k) or "").strip() for k in OWN_FACTS)


def normalize_channels(value: str) -> str:
    """Коды через запятую или пробел в каноническую строку «tg, vk». Пусто и одни «site» дают пустую строку (только
    сайт). Незнакомый код (в том числе похожий знак другого алфавита) это bad_value, а не молчаливая потеря."""
    codes = set()
    for part in re.split(r"[,;\s]+", value.strip().lower()):
        if not part or part == "site":
            continue
        if part not in CHANNELS:
            raise BriefError("bad_value")
        codes.add(part)
    return ", ".join(c for c in CHANNELS if c in codes)


class BriefError(ValueError):
    """code: unknown_field, bad_value, too_long, too_large.

    field: имя поля брифа из FIELDS (для unknown_field не заполняется: это чужая строка клиента); limit: предел в знаках
    (у too_long предел поля, у too_large предел всего брифа). Кабинет называет по ним поле и причину."""

    def __init__(self, code, field=None, limit=None):
        super().__init__(code)
        self.code = code
        self.field = field
        self.limit = limit


def clean(patch) -> dict:
    """Проверить часть брифа. Пустая строка значит «очистить поле». Неизвестные поля отклоняются."""
    if not isinstance(patch, dict):
        raise BriefError("bad_value")
    out = {}
    for key, value in patch.items():
        if key not in FIELDS:
            raise BriefError("unknown_field")
        if not isinstance(value, str):
            raise BriefError("bad_value", key)
        try:
            value.encode("utf-8")  # одиночные суррогаты (\ud800) база не примет
        except UnicodeEncodeError:
            raise BriefError("bad_value", key) from None
        value = pii.unify_lines(pii.strip_invisible(_CONTROL.sub("", value))).strip()
        limit = LIMITS.get(key, DEFAULT_LIMIT)
        if len(value) > limit:
            raise BriefError("too_long", key, limit)
        if key == "channels":
            try:
                value = normalize_channels(value)
            except BriefError:
                raise BriefError("bad_value", key) from None
        out[key] = value
    return out


def get(db: Session, client_id) -> Brief | None:
    return db.get(Brief, client_id)


def save(db: Session, client_id, user_id, patch) -> Brief:
    """Слить часть в бриф клиента и зафиксировать. client_id только из сессии вызывающего.

    Строка блокируется (FOR UPDATE), чтобы две одновременные правки разных полей не затерли друг друга.
    Первое сохранение одновременно из двух вкладок: проигравший повторяет вставку один раз (apply, точка сохранения).
    """
    row = apply(db, client_id, user_id, patch)
    db.commit()
    return row


def locked(db: Session, client_id) -> Brief:
    """Строка анкеты под блокировкой FOR UPDATE; нет строки: вставляется пустая. Вставка идет в точке сохранения
    (SAVEPOINT): если ту же первую строку одновременно вставила другая вкладка, откатывается только вставка, а не
    транзакция вызывающего (черновик «О компании» и журнал), и строка читается заново под блокировкой. Без commit."""
    row = db.scalar(select(Brief).where(Brief.client_id == client_id).with_for_update()
                    .execution_options(populate_existing=True))
    if row is not None:
        return row
    try:
        with db.begin_nested():
            row = Brief(client_id=client_id, data={})
            db.add(row)
            db.flush()
        return row
    except IntegrityError:
        row = db.scalar(select(Brief).where(Brief.client_id == client_id).with_for_update()
                        .execution_options(populate_existing=True))
        if row is None:
            raise
        return row


def apply(db: Session, client_id, user_id, patch, row: Brief | None = None) -> Brief:
    """То же, что save, но без commit: часть транзакции вызывающего (подтверждение «О компании» пишет анкету, черновик и
    журнал одним commit, docs/COMPANY-PROFILE.md, раздел 8.3). Проверки и пределы те же (clean, MAX_TOTAL)."""
    patch = clean(patch)
    if row is None:
        row = locked(db, client_id)
    data = dict(row.data or {})
    for key, value in patch.items():
        if value:
            data[key] = value
        else:
            data.pop(key, None)
    if sum(len(v) for v in data.values()) > MAX_TOTAL:
        raise BriefError("too_large", None, MAX_TOTAL)
    row.data, row.updated_at, row.updated_by = data, now(), user_id
    db.flush()
    return row


def cloud_view(data: dict) -> dict:
    """Только поля из белого списка: основа облачного брифа (Issue #16)."""
    return {k: v for k, v in data.items() if k in CLOUD_FIELDS and v}


def view(row: Brief | None) -> dict:
    if row is None:
        return {"data": {}, "updated_at": None}
    return {"data": {k: v for k, v in row.data.items() if k in FIELDS}, "updated_at": row.updated_at.isoformat()}


# ---------- облачный бриф (Issue #96, решение 20, docs/CONTENT-QUALITY.md раздел 9) ----------
# Порядок и заголовки фиксированы: файл content/<клиент>/brief-public.md должен совпадать с text байт в байт,
# тогда brief_sha карточки статьи (первые 12 знаков sha256 файла) сверяется с кабинетом.
PUBLIC_SECTIONS = (
    ("company", "Компания"),
    ("services", "Услуги и товары"),
    ("price_note", "Цены"),
    ("experience", "Опыт компании"),
    ("sources", "Разрешенные источники фактов"),
    ("topic", "Тематика"),
    ("audience", "Клиенты"),
    ("regions", "Регионы"),
    ("competitors", "Конкуренты"),
    ("goal", "Цель"),
    ("tone", "Тон текстов"),
    ("banned_words", "Запретные слова и обещания"),
    ("facts", "Факты и ограничения"),
)
# Поля класса EXPORT, которые попадают в файл не разделом, а строкой настройки перед разделами (после `domain:`):
# значение собирает сервер из проверенного перечня (CHANNELS), а не берет текстом клиента.
PUBLIC_SETTINGS = ("channels",)
REQUIRED = ("company", "services", "regions")
# Поля с названиями компаний и городов: в черновике профиля (company_draft) имя из словаря рядом с заглавным словом
# («Салон Анна», «Город Владимир») там не ловим. Остальные правила ФИО действуют.
NAME_FREE_FIELDS = frozenset({"company", "regions", "competitors"})
# Слова названия метками не заменяются (public_words), а «Чем занимается компания» может быть текстом в несколько
# абзацев. Названием считается только первая строка не длиннее NAME_MAX знаков («Салон Анна»): имя человека в остальном
# тексте и в длинной строке («Директор Анна Смирнова») прячется.
NAME_MAX = 100
SHA_LEN = 12

# Версия схемы выгрузки: состав и порядок разделов, их заголовки, строки domain: и channels:. Пишется в журнал каждой
# выгрузки (brief_export.schema_version), чтобы знать, какие поля ушли получателю.
# Отпечаток считается по PUBLIC_SETTINGS и PUBLIC_SECTIONS (состав, порядок, заголовки); перевод поля в класс export
# или из него меняет разделы (check_schema), а значит и отпечаток. Перевод между pii и server выгрузку не меняет и
# отпечаток не трогает. Тест сверяет отпечаток с EXPORT_SCHEMA_PINS и падает, пока версия не поднята и не записана.
EXPORT_SCHEMA_VERSION = 2
# Версия 2 (решение 106, Issue #327): добавлена строка channels: (только если выбран канал кроме сайта; текст брифа без
# каналов остался прежним байт в байт, поэтому brief_sha уже выгруженных брифов не изменился).
# Значения не менять: новая схема получает новую версию и новую строку.
EXPORT_SCHEMA_PINS = {1: "27755f75121c", 2: "7e1dbf5d1e12"}


class SchemaError(RuntimeError):
    """Перечень полей брифа рассогласован: поле без класса, неизвестный класс или разделы не совпадают с EXPORT."""


def check_schema(fields=FIELDS, classes=FIELD_CLASS, sections=PUBLIC_SECTIONS, settings=PUBLIC_SETTINGS) -> None:
    """Каждое поле формы классифицировано, разделы и строки настроек облачного брифа это ровно поля EXPORT. Не assert:
    проверка не должна исчезать при запуске python -O."""
    unclassified = sorted(set(fields) - set(classes))
    if unclassified:
        raise SchemaError(f"поле брифа без класса выгрузки: {', '.join(unclassified)}")
    stray = sorted(set(classes) - set(fields))
    if stray:
        raise SchemaError(f"класс выгрузки у неизвестного поля: {', '.join(stray)}")
    bad = sorted(k for k, c in classes.items() if c not in (EXPORT, PII, SERVER))
    if bad:
        raise SchemaError(f"неизвестный класс выгрузки: {', '.join(bad)}")
    keys = [k for k, _ in sections] + list(settings)
    if len(keys) != len(set(keys)) or set(keys) != {k for k, c in classes.items() if c == EXPORT}:
        raise SchemaError("разделы облачного брифа не совпадают с полями класса export")


def schema_fingerprint(sections=PUBLIC_SECTIONS, settings=PUBLIC_SETTINGS) -> str:
    """Отпечаток схемы выгрузки (12 знаков sha256): строки настроек (domain и из PUBLIC_SETTINGS) и разделы по порядку.
    Схема версии 1 (одна строка domain) дает прежний отпечаток, пока PUBLIC_SETTINGS пуст."""
    canon = "\n".join(["domain"] + list(settings) + [f"{k}\t{t}" for k, t in sections])
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()[:SHA_LEN]


check_schema()


def site_domain(db: Session, client_id) -> str | None:
    """Домен сайта клиента (публичные данные) для строки `domain:` брифа. Нет сайта или адрес не разобрать: None."""
    url = db.scalar(select(Site.url).where(Site.client_id == client_id))
    if not url:
        return None
    try:
        host = urlsplit(url if "//" in url else "//" + url).hostname
    except ValueError:
        return None
    if not host or not re.fullmatch(r"[a-z0-9.-]+\.[a-z0-9-]{2,}", host):
        return None
    return host


# Настройки, которые scripts/check_articles.py читает из файла брифа построчно: в тексте клиента они не действуют.
# Правило то же, что в scripts/check_articles.py (brief_domain, brief_channels), но с запасом: любой пробел, кроме
# перевода строки, и без учета регистра. Переводы строки к этому моменту единые, невидимые знаки удалены. Пробелы
# в начале строки назад не отдаем («*+»): иначе время растет как квадрат их числа.
_SETTING_LINE = re.compile(r"(?im)^([^\S\n]*+[-*]?[^\S\n]*(?:domain|домен|сайт|channels|каналы)\s*:)")


def channels_line(data: dict) -> str | None:
    """Строка `channels: site, tg, vk` из поля каналов брифа или None (только сайт: строки нет, check_articles сам
    считает «нет строки = только site»). Коды из сохраненного значения проходят проверку еще раз: в файл не попадает
    ничего, кроме кодов из CHANNELS, даже если в базе окажется чужое значение."""
    raw = data.get("channels") or ""
    try:
        codes = normalize_channels(raw) if isinstance(raw, str) else ""
    except BriefError:
        codes = ""
    return f"channels: site, {codes}" if codes else None


def public_words(data: dict) -> frozenset[str]:
    """Слова названия компании, конкурентов и городов: в файлах для авторов их метками не заменяем."""
    first = (data.get("company") or "").strip().partition("\n")[0]
    return labels.public_words("%s\n%s" % (first if len(first) <= NAME_MAX else "", data.get("competitors") or ""),
                               data.get("regions") or "")


def client_words(db: Session, client_id) -> frozenset[str]:
    """То же для остальных текстов клиента, которые уходят за границу."""
    row = db.get(Brief, client_id)
    return public_words(row.data if row else {})


@lru_cache(maxsize=64)
def _hidden(values: tuple[tuple[str, str], ...], keep: frozenset[str]) -> tuple[str | tuple[str, ...], ...]:
    """Поля анкеты с метками вместо личных данных, номера меток общие. Спрятать не вышло: виды находок."""
    found = labels.Labels()
    out: list[str | tuple[str, ...]] = []
    for key, value in values:
        try:
            out.append(found.hide(value, keep=keep, towns=key == "regions"))
        except labels.Leak as e:
            out.append(tuple(e.kinds))
    return tuple(out)


def hidden_fields(data: dict) -> dict[str, str | tuple[str, ...]]:
    keys = [key for key, _ in PUBLIC_SECTIONS]
    values = tuple((key, pii.strip_invisible((data.get(key) or "").strip())) for key in keys)
    return dict(zip(keys, _hidden(values, public_words(data)), strict=True))


LABELS_NOTE = ("Метки %s1 и %s1 стоят вместо имен людей и контактов. В статью их не переносите: пишите без имени "
               "(«наш мастер»)." % (labels.NAME, labels.OTHER))


def public_text(data: dict, domain: str | None = None) -> str:
    """Текст облачного брифа: только поля белого списка, детерминированно (одни данные дают одни байты). Имена людей и
    контакты заменены метками (Катя 29.12.2026). Поле, где спрятать не вышло, стоит как есть, и бриф с ним не уходит
    (cloud_findings): человек видит, что исправить."""
    lines = ["# Облачный бриф", ""]
    if domain:
        lines += [f"domain: {domain}", ""]
    chan = channels_line(data)
    if chan:
        lines += [chan, ""]
    hidden = hidden_fields(data)
    if any(isinstance(value, str) and labels.LABEL.search(value) for value in hidden.values()):
        lines += [LABELS_NOTE, ""]
    for key, title in PUBLIC_SECTIONS:
        value = (data.get(key) or "").strip()
        if value:
            shown = hidden[key]
            value = shown if isinstance(shown, str) else pii.strip_invisible(value)  # остальное не переписываем
            lines += [f"## {title}", "", _SETTING_LINE.sub(r"\\\1", value), ""]
    return "\n".join(lines)


def public_full_sha(text: str) -> str:
    """Полный sha256: им владелец подтверждает версию. Короткий хеш подбирается за секунды (пара текстов с равными
    12 знаками), поэтому допуск по нему недопустим."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def shas_before_channels(data: dict, domain: str | None = None) -> set[str]:
    """Полные sha256 того же облачного брифа до того, как в него добавили часть нынешних каналов. Каналов пять, поэтому
    вариантов не больше 31. Убранный канал сюда не входит: статья могла быть написана вместе с постом для него."""
    try:
        now = [c for c in normalize_channels(data.get("channels") or "").split(", ") if c]
    except (BriefError, AttributeError):  # в базе чужое значение: строки каналов в тексте нет, сравнивать нечего
        return set()
    return {public_full_sha(public_text({**data, "channels": ", ".join(some)}, domain))
            for n in range(len(now)) for some in combinations(now, n)}


def public_sha(text: str) -> str:
    """brief_sha карточки статьи: подсказка проверяющему, не допуск."""
    return public_full_sha(text)[:SHA_LEN]


def cloud_findings(data: dict) -> list[dict]:
    """Что в облачном брифе не удалось заменить метками: [{field, kind}], без самих фрагментов."""
    return [{"field": key, "kind": kind} for key, value in hidden_fields(data).items() if isinstance(value, tuple)
            for kind in value]


def deletion_pending(db: Session, client_id) -> bool:
    """У клиента действующая заявка на удаление данных (new, approved или done, решение 79): облачный бриф не
    выгружается за пределы России. Отозванная (withdrawn) и отклоненная (declined) заявки выгрузку не закрывают.
    done закрывает: исполнение идет по шагам, строка клиента с брифом может еще существовать."""
    closing = ("new", "approved", "done")
    return db.scalar(select(DeletionRequest.id).where(DeletionRequest.client_id == client_id,
                                                      DeletionRequest.status.in_(closing))) is not None


def public_state(db: Session, client_id, row: Brief | None = None) -> dict:
    """Что получит ИИ-автор. ready: заполнены обязательные поля и автопроверка ничего не нашла.
    approved: владелец просмотрел именно эту версию (approved_sha совпадает с текущей).
    deletion_pending: есть действующая или исполненная заявка на удаление, просмотр и выгрузка закрыты (409)."""
    row = row if row is not None else db.get(Brief, client_id)
    data = row.data if row else {}
    text = public_text(data, site_domain(db, client_id))
    full = public_full_sha(text)
    findings = cloud_findings(data)
    missing = [k for k in REQUIRED if not (data.get(k) or "").strip()]
    return {
        "text": text,
        "sha": full[:SHA_LEN],
        "full_sha": full,
        "findings": findings,
        "missing": missing,
        "ready": not findings and not missing,
        "approved": bool(row and row.approved_sha and row.approved_sha == full),
        "approved_at": row.approved_at.isoformat() if row and row.approved_at and row.approved_sha == full else None,
        "exported_sha": row.exported_sha[:SHA_LEN] if row and row.exported_sha else None,
        "exported_at": row.exported_at.isoformat() if row and row.exported_at else None,
        "deletion_pending": deletion_pending(db, client_id),
        "schema_version": EXPORT_SCHEMA_VERSION,
        # куда класть выгруженный файл: каталог статей клиента это его slug в базе; генерация и импорт статей находят
        # клиента по этому имени (Issue #320). Читаемый slug задается до выгрузки брифа (Issue #457), потом не меняется
        "path": f"content/{db.scalar(select(Client.slug).where(Client.id == client_id))}/brief-public.md",
    }


def _locked(db: Session, client_id) -> Brief:
    # Строка клиента FOR SHARE до проверки заявки: подача заявки берет ее FOR UPDATE (deletion_routes.create),
    # поэтому заявка и выгрузка идут по очереди, а не «проверили, заявка пришла, выгрузили» (приемка PR 369).
    db.execute(select(Client.id).where(Client.id == client_id).with_for_update(read=True))
    row = db.scalar(select(Brief).where(Brief.client_id == client_id).with_for_update()
                    .execution_options(populate_existing=True))
    if row is None:
        raise BriefError("no_brief")
    return row


def _check_ready(db: Session, row: Brief, sha: str) -> dict:
    """Общая проверка для просмотра и выгрузки. Порядок кодов: версия устарела, пусто, найдены ПДн."""
    state = public_state(db, row.client_id, row)
    if not isinstance(sha, str) or sha != state["full_sha"]:
        raise BriefError("stale")  # бриф изменился после того, как владелец его открыл
    if state["missing"]:
        raise BriefError("incomplete")
    if state["findings"]:
        raise BriefError("pii_found")
    return state


def approve_public(db: Session, client_id, user_id, sha: str) -> dict:
    """Владелец просмотрел облачный бриф версии sha (полный sha256).
    Только версия без находок и с обязательными полями."""
    row = _locked(db, client_id)
    if deletion_pending(db, client_id):
        raise BriefError("deletion_pending")
    _check_ready(db, row, sha)
    row.approved_sha, row.approved_at, row.approved_by = sha, now(), user_id
    db.flush()
    return public_state(db, client_id, row)


# Получатели выгрузки (решение 87): куда кладется файл content/<клиент>/brief-public.md. Оба репозитория на GitHub,
# то есть за пределами России. ech публичный: туда только собственный клиент Echo AI (граница публичного репозитория,
# решение 83, scripts/check_public_content.py), внешний клиент идет в закрытый ech-content. Новый получатель это
# правка кода, CHECK в базе и запись в docs/DECISIONS.md, а не значение из запроса.
RECIPIENTS = {
    "ech-content": "закрытый репозиторий содержимого клиентов ech-content (GitHub)",
    "ech": "публичный репозиторий ech (GitHub), только собственный клиент Echo AI",
}
# совпадает с PUBLIC_CLIENTS границы CI (scripts/check_public_content.py, тест сверяет); пустеет после переноса
# содержимого Echo AI в ech-content (решение 99, Issue #440)
PUBLIC_REPO_CLIENTS = frozenset({"echo-ai"})


def export_public(db: Session, client_id, sha: str, user_id=None, recipient: str | None = None, *,
                  once: bool = False) -> dict:
    """Отдать текст облачного брифа для файла content/<клиент>/brief-public.md и записать выгрузку в журнал.
    Только версия, которую владелец просмотрел (approved_sha совпадает) и которая снова прошла автопроверку, и только
    названному получателю из RECIPIENTS. Журнал: версия схемы, полный хеш, выгруженные поля (без значений), получатель,
    путь, кто разрешил (просмотр) и кто выгрузил.
    once=True (канал входа, PR 829): повторная выгрузка той же версии тому же получателю по тому же пути новую
    строку журнала не пишет, пока прежняя не отмечена удаленной (копия в ech-content уже учтена); все проверки и
    блокировка те же. В ответе ключ journaled: записана ли новая строка."""
    if recipient not in RECIPIENTS:
        raise BriefError("bad_recipient")
    row = _locked(db, client_id)
    if deletion_pending(db, client_id):
        raise BriefError("deletion_pending")
    if service_hold.service_hold(db, client_id) is not None:  # suspended, closed, deleted (#627): выгрузка закрыта
        raise BriefError("service_hold")
    slug = db.scalar(select(Client.slug).where(Client.id == client_id))
    if recipient == "ech" and slug not in PUBLIC_REPO_CLIENTS:
        raise BriefError("recipient_not_allowed")  # бриф внешнего клиента в публичный репозиторий не уходит
    state = _check_ready(db, row, sha)
    if row.approved_sha != sha:
        raise BriefError("not_approved")
    path = f"content/{slug}/brief-public.md"
    if once and db.scalar(select(func.count()).select_from(BriefExport).where(
            BriefExport.client_ref == str(client_id), BriefExport.sha == sha, BriefExport.recipient == recipient,
            BriefExport.path == path, BriefExport.copy_deleted_at.is_(None))):
        return {**public_state(db, client_id, row), "text": state["text"], "journaled": False}
    at = now()
    row.exported_sha, row.exported_at = sha, at
    db.add(BriefExport(client_id=client_id, client_ref=str(client_id), sha=sha, schema_version=EXPORT_SCHEMA_VERSION,
                       fields=[k for k, _ in PUBLIC_SECTIONS if (row.data.get(k) or "").strip()]
                       + (["channels"] if channels_line(row.data) else []),
                       recipient=recipient, path=path, approved_by=row.approved_by,
                       approved_at=row.approved_at, exported_by=user_id, exported_at=at))
    db.flush()
    out = {**public_state(db, client_id, row), "text": state["text"]}
    if once:
        out["journaled"] = True
    return out


# ---------- производные копии (журнал выгрузки) ----------

def outstanding_copies(db: Session, client_ref: str) -> int:
    """Сколько выгруженных копий брифа клиента не отмечены удаленными у получателя. Работает и после удаления
    клиента (по client_ref): исполнение заявки на удаление не закончено, пока здесь не ноль."""
    return db.scalar(select(func.count()).select_from(BriefExport).where(
        BriefExport.client_ref == str(client_ref), BriefExport.copy_deleted_at.is_(None))) or 0


def _uid(user_id) -> str | None:
    return str(user_id) if user_id else None


def export_view(e: BriefExport) -> dict:
    """Строка журнала без ПДн: люди только по id (логины и почты не отдаем, как в журнале платформы)."""
    return {"id": str(e.id), "sha": e.sha[:SHA_LEN], "full_sha": e.sha, "schema_version": e.schema_version,
            "fields": list(e.fields), "recipient": e.recipient, "recipient_label": RECIPIENTS.get(e.recipient),
            "path": e.path, "approved_at": e.approved_at.isoformat() if e.approved_at else None,
            "approved_by": _uid(e.approved_by), "exported_at": e.exported_at.isoformat(),
            "exported_by": _uid(e.exported_by),
            "copy_deleted_at": e.copy_deleted_at.isoformat() if e.copy_deleted_at else None,
            "copy_deleted_by": _uid(e.copy_deleted_by)}


def exports(db: Session, client_ref: str, limit: int = 100) -> list[BriefExport]:
    return list(db.scalars(select(BriefExport).where(BriefExport.client_ref == str(client_ref))
                           .order_by(BriefExport.exported_at.desc(), BriefExport.id).limit(limit)))


def mark_copy_deleted(db: Session, export_id, user_id) -> list[BriefExport]:
    """Отметить, что копия удалена у получателя. Файл в git удаляется вместе с историей, поэтому отметка закрывает эту
    и все более ранние неудаленные выгрузки того же клиента тому же получателю по тому же пути файла (путь меняется со
    slug клиента: удаление content/<новый slug>/ не удаляет content/<старый slug>/). Повтор: copy_already_deleted."""
    e = db.scalar(select(BriefExport).where(BriefExport.id == export_id).with_for_update())
    if e is None:
        raise BriefError("not_found")
    if e.copy_deleted_at is not None:
        raise BriefError("copy_already_deleted")
    rows = list(db.scalars(select(BriefExport).where(
        BriefExport.client_ref == e.client_ref, BriefExport.recipient == e.recipient, BriefExport.path == e.path,
        BriefExport.exported_at <= e.exported_at, BriefExport.copy_deleted_at.is_(None)).with_for_update()))
    at = now()
    for r in rows:
        r.copy_deleted_at, r.copy_deleted_by = at, user_id
    db.flush()
    return rows
