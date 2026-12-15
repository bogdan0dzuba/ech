"""Ключи шлюза ИИ, которые админ вводит в кабинете (решение 48). Шлюз OpenAI-совместимый: шлюз Beget
(https://api-llm.beget.com/v1), routerai.ru (https://routerai.ru/api/v1) и любой другой с GET {base_url}/models.

Инварианты:
- ключ хранится только зашифрованным (crypto.py, TOKEN_ENC_KEY вне базы и репозитория), наружу не отдается
  ни в одном ответе, журнале действий и сообщении об ошибке; админ видит только последние 4 символа;
- AAD шифртекста содержит id строки и base_url: сохраненный ключ нельзя отправить на другой адрес, сменив только
  адрес (новый адрес = новый ключ);
- проверка ходит только по https на порт 443 к публичному адресу (защита от SSRF из site_probe), без перехода по
  редиректам, поэтому заголовок с ключом не уходит на чужой адрес;
- сервер этим ключом пока только проверяет список моделей. Генерацию статей на сервере включает отдельное
  решение (решение 2 не меняется).
"""
import json
import re
import uuid
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from echo_api import crypto
from echo_api import site_probe as sp
from echo_api.models import PlatformAuditLog, PlatformSecret, now

KIND = "ai_gateway"
AAD_CLIENT = "platform"  # ключи компании, а не клиента: в AAD вместо client_id
CHECK_INTERVAL = timedelta(seconds=10)
MODELS_LIMIT = 2 * 1024 * 1024
MODELS_SHOWN = 300
HINT_MIN_LEN = 20  # короткому ключу 4 последних символа выдали бы заметную часть
KEY_RE = re.compile(r"[\x21-\x7e]{8,500}")  # печатный ASCII без пробелов: перевод строки в заголовке недопустим
MODEL_RE = re.compile(r"[A-Za-z0-9._:/@+\-]{0,200}")
CHECK_ERRORS = (
    "unauthorized", "not_found", "unreachable", "tls", "timeout", "blocked_address", "bad_response", "key_unreadable",
    "models_public",
)


class InputError(ValueError):
    """code уходит в ответ API как {"error": code}; значение поля в нем не упоминается."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def normalize_base_url(raw: str) -> str:
    """https, доменное имя, порт 443, без логина, запроса и фрагмента. Конечный «/» отбрасывается."""
    if not isinstance(raw, str):
        raise InputError("bad_base_url")
    value = raw.strip()
    if not value.lower().startswith("https://") or len(value) > 300 or any(c in value for c in "?#"):
        raise InputError("bad_base_url")
    try:
        scheme, host, _port, path = sp.parse_url(value)
    except sp.ProbeError:
        raise InputError("bad_base_url") from None
    if scheme != "https":
        raise InputError("bad_base_url")
    result = "https://%s%s" % (host, path.rstrip("/"))
    if len(result) > 300:  # имя в IDNA и путь в %-кодировке длиннее ввода; столбец String(300)
        raise InputError("bad_base_url")
    return result


def check_key(raw: str) -> str:
    if not isinstance(raw, str) or not KEY_RE.fullmatch(raw.strip()):
        raise InputError("bad_key")
    return raw.strip()


def check_model(raw: str) -> str:
    value = (raw or "").strip()
    if not MODEL_RE.fullmatch(value):
        raise InputError("bad_model")
    return value


def check_name(raw: str) -> str:
    value = " ".join((raw or "").split())
    if not 1 <= len(value) <= 64:
        raise InputError("bad_name")
    return value


def _field(row_id, base_url: str) -> str:
    return "key|%s|%s" % (row_id, base_url)


def _seal(row: PlatformSecret, key: str) -> None:
    row.key_enc = crypto.encrypt(key, AAD_CLIENT, KIND, _field(row.id, row.base_url))
    row.key_hint = key[-4:] if len(key) >= HINT_MIN_LEN else ""


def open_key(row: PlatformSecret) -> str:
    """Расшифровать ключ для запроса к шлюзу. Не печатать, не писать в журнал и в ответы."""
    return crypto.decrypt(row.key_enc, AAD_CLIENT, KIND, _field(row.id, row.base_url))


def _reset_check(row: PlatformSecret) -> None:
    row.status, row.check_error, row.checked_at = "unchecked", None, None
    row.models_count, row.model_found = None, None


def view(row: PlatformSecret, names: dict | None = None) -> dict:
    """Форма ответа совпадает с AiKey в web/src/api/types.ts. Ключа и шифртекста здесь нет и быть не должно."""
    return {
        "id": str(row.id),
        "name": row.name,
        "base_url": row.base_url,
        "model": row.model,
        "key_hint": ("…" + row.key_hint) if row.key_hint else "",
        "is_primary": row.is_primary,
        "status": row.status,
        "check_error": row.check_error,
        "checked_at": row.checked_at.isoformat() if row.checked_at else None,
        "models_count": row.models_count,
        "model_found": row.model_found,
        "updated_at": row.updated_at.isoformat(),
        "updated_by": (names or {}).get(row.updated_by),
    }


def audit(db: Session, actor, action: str, row: PlatformSecret, **extra) -> None:
    """Только имя, хост, модель и флаги. Ни ключа, ни его последних символов, ни шифртекста."""
    detail = {"name": row.name, "host": row.base_url.split("/")[2], "model": row.model}
    detail.update(extra)
    db.add(PlatformAuditLog(actor_user_id=actor.id, actor_role=actor.platform_role, action=action,
                            object_id=str(row.id), detail=detail))


def lock_kind(db: Session) -> None:
    """Сериализовать создание, изменение и удаление ключей (до блокировки строк): иначе одновременные создание
    и удаление основного оставят ключи без основного (уникальный индекс держит максимум один, не минимум)."""
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": "platform_secret:" + KIND})


def listing(db: Session) -> list[PlatformSecret]:
    return list(db.scalars(select(PlatformSecret).where(PlatformSecret.kind == KIND)
                           .order_by(PlatformSecret.is_primary.desc(), PlatformSecret.created_at)))


def _make_primary(db: Session, row: PlatformSecret) -> None:
    db.execute(update(PlatformSecret).where(PlatformSecret.kind == KIND, PlatformSecret.id != row.id,
                                            PlatformSecret.is_primary.is_(True)).values(is_primary=False))
    row.is_primary = True


def create(db: Session, actor, name: str, base_url: str, model: str, key: str, is_primary: bool) -> PlatformSecret:
    row = PlatformSecret(id=uuid.uuid4(), kind=KIND, name=check_name(name), base_url=normalize_base_url(base_url),
                         model=check_model(model), created_by=actor.id, updated_by=actor.id)
    _seal(row, check_key(key))
    _reset_check(row)
    first = db.scalar(select(PlatformSecret.id).where(PlatformSecret.kind == KIND).limit(1)) is None
    db.add(row)
    db.flush()
    if is_primary or first:
        _make_primary(db, row)
    else:
        row.is_primary = False
    audit(db, actor, "ai_key.create", row, key_changed=True, is_primary=row.is_primary)
    return row


def change(db: Session, actor, row: PlatformSecret, *, name=None, base_url=None, model=None, key=None,
           is_primary=None) -> PlatformSecret:
    """Смена адреса без нового ключа запрещена (key_required): иначе старый ключ ушел бы на новый адрес."""
    new_url = row.base_url if base_url is None else normalize_base_url(base_url)
    if new_url != row.base_url and key is None:
        raise InputError("key_required")
    changed = []
    if name is not None and check_name(name) != row.name:
        row.name = check_name(name)
        changed.append("name")
    if model is not None and check_model(model) != row.model:
        row.model = check_model(model)
        changed.append("model")
    if new_url != row.base_url:
        row.base_url = new_url
        changed.append("base_url")
    if key is not None:
        _seal(row, check_key(key))
        changed.append("key")
    if is_primary is True and not row.is_primary:
        _make_primary(db, row)
        changed.append("is_primary")
    elif is_primary is False and row.is_primary:
        raise InputError("primary_required")  # снять «основной» можно, только назначив основным другой ключ
    if {"base_url", "key", "model"} & set(changed):
        _reset_check(row)
    if changed:
        row.updated_by, row.updated_at = actor.id, now()
        audit(db, actor, "ai_key.update", row, fields=changed, key_changed="key" in changed)
    return row


def remove(db: Session, actor, row: PlatformSecret) -> None:
    """Удалили основной: основным становится самый старый из оставшихся (ключ есть, а основного нет не бывает)."""
    audit(db, actor, "ai_key.delete", row, was_primary=row.is_primary)
    was_primary = row.is_primary
    db.delete(row)
    db.flush()
    if was_primary:
        heir = db.scalar(select(PlatformSecret).where(PlatformSecret.kind == KIND)
                         .order_by(PlatformSecret.created_at, PlatformSecret.id).limit(1).with_for_update())
        if heir is not None:
            heir.is_primary = True
            audit(db, actor, "ai_key.primary", heir, reason="previous_deleted")


# ---------------------------------------------------------------- проверка ключа запросом /models

@dataclass
class CheckResult:
    status: str  # ok | unverified (адрес и список моделей есть, ключ так не проверить) | failed
    error: str | None
    models: list[str]
    models_count: int | None


ECHO_WINDOW = 12  # столько подряд идущих символов ключа в ответе шлюза считаются отражением ключа


def reflects_key(text: str, key: str) -> bool:
    """True, если в строке есть ключ или его кусок от ECHO_WINDOW символов (шлюз мог отразить ключ в ответе)."""
    if key in text:
        return True
    if len(key) < ECHO_WINDOW or len(text) < ECHO_WINDOW:
        return False
    windows = {key[i:i + ECHO_WINDOW] for i in range(len(key) - ECHO_WINDOW + 1)}
    return any(text[i:i + ECHO_WINDOW] in windows for i in range(len(text) - ECHO_WINDOW + 1))


def _parse_models(body: bytes):
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):  # очень вложенный ответ: не 500, а bad_response
        return None
    items = data.get("data") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return None
    ids = [x.get("id") for x in items if isinstance(x, dict)]
    return sorted({i for i in ids if isinstance(i, str) and 0 < len(i) <= 200})


_PROBE_ERRORS = {"timeout": "timeout", "tls": "tls", "blocked_address": "blocked_address"}


def fetch_models(base_url: str, key: str, fetcher=None) -> CheckResult:
    """GET {base_url}/models с ключом. Тело ответа и заголовки не сохраняются и не печатаются."""
    # ключ шлюза никогда не уходит на наш сервер: исключение для своих сайтов (решение 100) здесь не действует
    fetcher = fetcher or sp.Fetcher(own_hosts=frozenset())
    try:
        response = fetcher.get(base_url + "/models", MODELS_LIMIT, follow=False, request_headers={
            "Authorization": "Bearer " + key, "Accept": "application/json"})
    except sp.ProbeError as error:
        return CheckResult("failed", _PROBE_ERRORS.get(error.code, "unreachable"), [], None)
    if response.status in (401, 403):
        return CheckResult("failed", "unauthorized", [], None)
    if response.status == 404:
        return CheckResult("failed", "not_found", [], None)
    if response.status != 200 or response.truncated:
        return CheckResult("failed", "bad_response", [], None)
    ids = _parse_models(response.body)
    if ids is None:
        return CheckResult("failed", "bad_response", [], None)
    if any(reflects_key(i, key) for i in ids):
        # Шлюз вернул ключ (или его кусок) в списке моделей: ответ не отдаем и не сохраняем (решение 48)
        return CheckResult("failed", "bad_response", [], None)
    # У части шлюзов (так у OpenRouter) список моделей открыт без ключа: 200 еще не доказывает, что ключ верный.
    # Тот же запрос без ключа: отказ 401/403 значит, что ключ проверен; иначе честно «не проверен».
    try:
        anonymous = fetcher.get(base_url + "/models", MODELS_LIMIT, follow=False,
                                request_headers={"Accept": "application/json"})
    except sp.ProbeError:
        return CheckResult("unverified", "models_public", ids, len(ids))
    if anonymous.status in (401, 403):
        return CheckResult("ok", None, ids, len(ids))
    return CheckResult("unverified", "models_public", ids, len(ids))


def claim_check(db: Session, row: PlatformSecret) -> bool:
    """Не чаще раза в CHECK_INTERVAL на ключ: условный UPDATE, два одновременных нажатия не пройдут оба."""
    moment = now()
    done = db.execute(
        update(PlatformSecret)
        .where(PlatformSecret.id == row.id,
               PlatformSecret.check_claimed_at.is_(None) | (PlatformSecret.check_claimed_at < moment - CHECK_INTERVAL))
        .values(check_claimed_at=moment)
    ).rowcount
    db.commit()
    return done == 1


def store_check(db: Session, row_id, used_blob: bytes, used_url: str, used_model: str, result: CheckResult) -> bool:
    """Записать итог, только если за время проверки ключ, адрес и модель не сменили и строка жива: иначе итог
    про прежние настройки не пишется (и список моделей наружу не отдается)."""
    found = (used_model in result.models) if (used_model and result.models_count is not None) else None
    done = db.execute(
        update(PlatformSecret)
        .where(PlatformSecret.id == row_id, PlatformSecret.key_enc == used_blob, PlatformSecret.base_url == used_url,
               PlatformSecret.model == used_model)
        .values(status=result.status, check_error=result.error, checked_at=now(),
                models_count=result.models_count, model_found=found)
    ).rowcount
    return done == 1


def primary(db: Session):
    """(base_url, model, key) основного ключа или None. Для будущего серверного кода; ключ не печатать."""
    row = db.scalar(select(PlatformSecret).where(PlatformSecret.kind == KIND, PlatformSecret.is_primary.is_(True)))
    if row is None:
        return None
    return row.base_url, row.model, open_key(row)


def rewrap_all(db: Session) -> tuple[int, int]:
    """После смены TOKEN_ENC_KEY: перешифровать ключи новым ключом (как connections.rewrap_all)."""
    done = unreadable = 0
    for row in db.scalars(select(PlatformSecret).where(PlatformSecret.kind == KIND).with_for_update()):
        field = _field(row.id, row.base_url)
        try:
            if crypto.needs_rewrap(row.key_enc, AAD_CLIENT, KIND, field):
                row.key_enc = crypto.encrypt(crypto.decrypt(row.key_enc, AAD_CLIENT, KIND, field),
                                             AAD_CLIENT, KIND, field)
                done += 1
        except crypto.KeyUnavailable:
            db.rollback()
            raise
        except crypto.CryptoError:
            unreadable += 1
    db.commit()
    return done, unreadable
